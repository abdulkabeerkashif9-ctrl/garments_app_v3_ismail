"""Import a buyer tech pack (PDF) into Inquiry Cost Sheet Garment.

The parser targets the bonprix "Export_<style>_<id>.pdf" layout:
  p1  style header, brand/department, construction details
  p2  size range with size ratios, washing instructions, colour table
  p3  material data (fabric quality, composition, fabric type, GSM)
  p7+ sketch / measurement pages (season, description, measures table)

Only existing ICSG fields and the Fabric Calculations table are filled.

`parse_tech_pack_text` is pure Python (no frappe) so it can be unit tested;
`import_tech_pack` is the whitelisted entry point used by the form.
"""

import io
import re

CM_PER_INCH = 2.54
FABRIC_CONSTANT = 1550  # sq. inches per sq. metre, same default as Fabric Calculations

SIZE_TOKEN = re.compile(
	r"(\d{2,3}/\d{2,3}|\b(?:XXS|XS|S|M|L|XL|XXL|XXXL|[2-6]XL)\b)(?:\s*\(\s*([A-Z0-9]+)\s*\))?"
)
NUMBER = re.compile(r"^-?\d+(?:[.,]\d+)?$")


def _num(value):
	try:
		return float(str(value).replace(",", "."))
	except (TypeError, ValueError):
		return 0.0


def _lines(text):
	return [ln.strip() for ln in (text or "").splitlines()]


def _line_after(lines, header_startswith):
	for i, ln in enumerate(lines):
		if ln.startswith(header_startswith) and i + 1 < len(lines):
			return lines[i + 1]
	return ""


def _parse_sizes_header(chunk):
	sizes = []
	for m in SIZE_TOKEN.finditer(chunk):
		size = m.group(1)
		if size not in [s["size"] for s in sizes]:
			sizes.append({"size": size, "size_label": m.group(2) or ""})
	return sizes


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def parse_tech_pack_text(pages):
	"""Return a dict with everything we can read from the tech pack pages."""
	full = "\n".join(pages)
	lines = _lines(full)
	data = {
		"style_no": "",
		"style_name": "",
		"brand": "",
		"department": "",
		"negotiation_round": "",
		"product_manager": "",
		"season": "",
		"description": "",
		"based_on": "",
		"construction_details": "",
		"washing_instructions": "",
		"buyer_item_no": "",
		"item_description": "",
		"sizes": [],
		"colors": [],
		"materials": [],
		"measurements": [],
		"measurement_sizes": [],
	}

	# ---- style header ---------------------------------------------------- #
	m = re.search(r"Style:\s*(\d+)\s*-\s*\((.*?)\)", full)
	if m:
		data["style_no"], data["style_name"] = m.group(1), m.group(2).strip()
	else:
		m = re.search(r"Product:\s*(\d+)", full)
		if m:
			data["style_no"] = m.group(1)

	brand_line = _line_after(lines, "Brand Department")
	if brand_line:
		parts = brand_line.split()
		data["brand"] = parts[0] if parts else ""
		data["department"] = parts[1] if len(parts) > 1 else ""
		data["negotiation_round"] = " ".join(parts[2:])

	pm_line = _line_after(lines, "Product Manager")
	if pm_line:
		names = re.findall(r"[A-Z]\.\s*[\w\-]+", pm_line)
		data["product_manager"] = names[0] if names else pm_line

	# ---- construction block (page 1, after the people line) ------------- #
	if pages:
		p1 = _lines(pages[0])
		start = None
		for i, ln in enumerate(p1):
			if ln.startswith("Product Manager"):
				start = i + 2
				break
		if start is not None:
			block = [ln for ln in p1[start:] if ln]
			data["construction_details"] = "\n".join(block)

	# ---- sketch page header --------------------------------------------- #
	m = re.search(r"Season:\s*([^\s]+)", full)
	if m:
		data["season"] = m.group(1)
	m = re.search(r"Description:\s*(.*?)\s+Collection:", full)
	if m:
		data["description"] = m.group(1).strip()
	m = re.search(r"Based on:\s*(.*?)\s*Description:", full, re.S)
	if m:
		data["based_on"] = re.sub(r"\s+", "", m.group(1))

	# ---- washing -------------------------------------------------------- #
	data["washing_instructions"] = _line_after(lines, "Washing instructions")

	# ---- size range with ratios ----------------------------------------- #
	for i, ln in enumerate(lines):
		if ln.startswith("Item Number Item description"):
			header = ln
			j = i + 1
			while j < len(lines) and not re.match(r"^\d{4,}\s", lines[j]):
				header += " " + lines[j]
				j += 1
			sizes = _parse_sizes_header(header.replace("Item Number Item description", ""))
			if j < len(lines) and sizes:
				tokens = lines[j].split()
				values = tokens[-len(sizes):]
				if len(tokens) > len(sizes) and all(NUMBER.match(v) for v in values):
					data["buyer_item_no"] = tokens[0]
					data["item_description"] = " ".join(tokens[1:-len(sizes)])
					for s, v in zip(sizes, values):
						s["ratio"] = _num(v)
					data["sizes"] = sizes
			break

	# ---- colours -------------------------------------------------------- #
	color_re = re.compile(
		r"^(\d{4,})\s+(.+?)\s+(\d{2}-\d{4}(?:\s*TC[XGP])?)\s+(\S+)\s*(.*)$"
	)
	in_colors = False
	for ln in lines:
		if ln.startswith("Item Number Colordesign"):
			in_colors = True
			continue
		if not in_colors:
			continue
		m = color_re.match(ln)
		if not m:
			if ln and not re.match(r"^\d{4,}\s", ln):
				in_colors = False
			continue
		names = m.group(2).split()
		half = len(names) // 2
		if len(names) % 2 == 0 and names[:half] == names[half:]:
			design = name = " ".join(names[:half])
		else:
			design, name = names[0], " ".join(names[1:]) or names[0]
		remark = m.group(5).strip()
		data["colors"].append(
			{
				"buyer_item_no": m.group(1),
				"color_design": design,
				"color_name": name,
				"pantone_code": m.group(3),
				"buyer_color_no": m.group(4),
				"remark": "" if remark.upper() == "N/A" else remark,
			}
		)

	# ---- material data -------------------------------------------------- #
	mat_re = re.compile(
		r"^(\d{4,})\s+(\S+)\s+(\S+)\s+(\S+)\s+"
		r"(\d+\s*%\s*[A-Za-z]+(?:[\s,/]+\d+\s*%\s*[A-Za-z]+)*)\s+(.*)$"
	)
	for i, ln in enumerate(lines):
		m = mat_re.match(ln)
		if not m:
			continue
		rest = m.group(6)
		ft = re.match(r"^(.*?)\s+[A-Z][\w ]*?\s-\s", rest)
		fabric_type = (ft.group(1) if ft else rest).strip()
		# construction text runs until the "<weight> <unit>" line
		construction, gsm = [], 0.0
		tail = rest[len(fabric_type):].strip()
		if tail:
			construction.append(tail)
		for nxt in lines[i + 1 :]:
			w = re.match(r"^(\d+(?:[.,]\d+)?)\s*g/m²?\s*(\S*)$", nxt)
			if w:
				gsm = _num(w.group(1))
				break
			if nxt:
				construction.append(nxt)
		if not gsm:
			w = re.search(r"Weight\s*-\s*(\d+(?:[.,]\d+)?)\s*g/m", "\n".join(construction))
			gsm = _num(w.group(1)) if w else 0.0
		data["materials"].append(
			{
				"buyer_item_no": m.group(1),
				"component": m.group(3),
				"fabric_quality": m.group(4),
				"composition": m.group(5),
				"fabric_type": fabric_type,
				"gsm": gsm,
				"construction": "\n".join(construction),
			}
		)

	# ---- measures (not gradings) ---------------------------------------- #
	for i, ln in enumerate(lines):
		if ln != "Measures":
			continue
		header = lines[i + 1] if i + 1 < len(lines) else ""
		sizes = [s["size"] for s in _parse_sizes_header(header)]
		data["measurement_sizes"] = sizes
		n = len(sizes)
		for row in lines[i + 2 :]:
			tokens = row.split()
			if len(tokens) < n + 3 or not re.match(r"^[A-Z][A-Z0-9]{0,4}$", tokens[0]):
				if data["measurements"]:
					break
				continue
			tail = tokens[-(n + 1) :]
			if not all(NUMBER.match(t) for t in tail):
				break
			data["measurements"].append(
				{
					"code": tokens[0],
					"description": " ".join(tokens[1 : -(n + 1)]),
					"tolerance": _num(tail[0]),
					"values": dict(zip(sizes, [_num(t) for t in tail[1:]])),
				}
			)
		break

	return data


def pick_base_size(data):
	"""Size with the highest ratio, else the middle size of the measures table."""
	if data["sizes"] and any(s.get("ratio") for s in data["sizes"]):
		return max(data["sizes"], key=lambda s: s.get("ratio") or 0)["size"]
	sizes = data["measurement_sizes"] or [s["size"] for s in data["sizes"]]
	return sizes[len(sizes) // 2] if sizes else ""


def _measure(data, base_size, *matchers):
	"""First measurement whose code+description matches all matchers."""
	for row in data["measurements"]:
		key = (row["code"] + " " + row["description"]).lower()
		if all(mt in key for mt in matchers):
			return row["values"].get(base_size) or 0.0
	return 0.0


def fabric_consumption(data, base_size):
	"""Body/sleeve dimensions (inches) and an estimated gross kg per dozen.

	Uses the same convention as the Fabric Calculations grid:
	  constant 1550 (in²/m²), half-chest and half-sleeve widths, x2 panels.
	"""
	gsm = data["materials"][0]["gsm"] if data["materials"] else 0.0
	length_cm = _measure(data, base_size, "ps ") or _measure(data, base_size, "full length")
	chest_cm = _measure(data, base_size, "bust") or _measure(data, base_size, "chest")
	sleeve_len_cm = _measure(data, base_size, "length of sleeve")
	sleeve_w_cm = _measure(data, base_size, "upper sleeve")

	to_in = lambda cm: round(cm / CM_PER_INCH, 2) if cm else 0.0
	body_length, chest = to_in(length_cm), to_in(chest_cm)
	sleeve_length, sleeve_width = to_in(sleeve_len_cm), to_in(sleeve_w_cm)

	# grams per piece: front+back panels, same formula as the old body_gross calc
	grams_piece = ((body_length + sleeve_length) * chest * (gsm or 0) / FABRIC_CONSTANT) * 2
	gross_dzn = round(grams_piece * 12 / 1000, 3)
	sleeve_gross = round((sleeve_length * sleeve_width * (gsm or 0) * 2) / FABRIC_CONSTANT, 3)

	return {
		"gsm": gsm,
		"constant": FABRIC_CONSTANT,
		"body_length": body_length,
		"chestbust": chest,
		"sleeve_length": sleeve_length,
		"sleeve_width": sleeve_width,
		"gross_dzn": gross_dzn,
		"body_gross": round(gross_dzn / 12, 4) if gross_dzn else 0.0,
		"sleeve_gross": sleeve_gross,
		"wastage_percentage": 0,
		"wastage": 0,
		"total_body_gross": round(gross_dzn / 12, 4) if gross_dzn else 0.0,
	}


def build_payload(data, order_qty=0, resolve=None):
	"""Map parsed data onto the existing ICSG fields and Fabric Calculations.

	`resolve(doctype, value)` returns an existing record name or None.
	Nothing is created here: unknown masters are returned in `unresolved`.
	"""
	resolve = resolve or (lambda doctype, value: None)
	base_size = pick_base_size(data)
	material = data["materials"][0] if data["materials"] else {}
	warnings = []

	description = data["description"] or data["item_description"]
	if material:
		fabric = " ".join(
			str(v)
			for v in (
				material.get("composition"),
				material.get("fabric_type"),
				f"{material['gsm']:g} GSM" if material.get("gsm") else "",
				f"({material['fabric_quality']})" if material.get("fabric_quality") else "",
			)
			if v
		)
		description = f"{description}\nFabric: {fabric}" if description else f"Fabric: {fabric}"

	fields = {
		"product_name": data["style_name"] or data["description"],
		"product_description": description,
		"season": data["season"],
		"pdm_key": data["style_no"],
	}

	# Masters that don't exist yet: the form asks the user to pick a
	# replacement or create them, then puts the result into `targets`.
	unresolved = {}

	def missing(doctype, value, target, label=None, **create):
		key = f"{doctype}::{value}"
		entry = unresolved.setdefault(
			key,
			{"key": key, "doctype": doctype, "value": value, "label": label or doctype, "targets": [], "create": create},
		)
		entry["targets"].append(target)

	def link(fieldname, doctype, *candidates, label=None, **create):
		candidates = [c for c in candidates if c]
		for value in candidates:
			name = resolve(doctype, value)
			if name:
				fields[fieldname] = name
				return
		if candidates:
			missing(doctype, candidates[0], {"field": fieldname}, label, **create)

	link("buyer_name", "Customer", data["brand"], label="Buyer (Customer)")
	link(
		"article_no",
		"Article",
		data["style_no"],
		label="Article",
		article_name=data["style_name"] or data["style_no"],
		article_description=data["description"],
		gsm=material.get("gsm") or 0,
		item_group="",
		uom="",
	)
	link("style", "Style", data["style_name"], label="Style")
	link("product", "Product Type", data["style_name"], data["description"], label="Product Type")
	sizes = [s["size"] for s in data["sizes"]] or data["measurement_sizes"]
	if sizes:
		link(
			"size_range", "Size", f"{sizes[0]}-{sizes[-1]}", f"{sizes[0]} - {sizes[-1]}", f"{sizes[0]}/{sizes[-1]}",
			label="Size Range",
		)

	fabric_calculations = []
	if data["measurements"] or material:
		calc = fabric_consumption(data, base_size)

		calc["part"] = resolve("Part", "Body") or ""
		if not calc["part"]:
			missing("Part", "Body", {"table": "fabric_calculations", "field": "part"}, "Part")

		quality = material.get("fabric_quality", "")
		calc["item_code"] = (resolve("Item", quality) if quality else None) or ""
		if quality and not calc["item_code"]:
			missing(
				"Item", quality, {"table": "fabric_calculations", "field": "item_code"}, "Fabric Item",
				item_name=" ".join(filter(None, [quality, material.get("composition"), material.get("fabric_type")])),
				item_group="Fabric", uom="Kg",
			)

		# Colours remarked "Body" are the fabric colours; the rest are print colours.
		body = [c for c in data["colors"] if "body" in (c.get("remark") or "").lower()]
		for idx, c in enumerate(body or data["colors"] or [{}]):
			row = dict(calc)
			name = c.get("color_name", "")
			row["color"] = (resolve("Color", name) if name else None) or ""
			if name and not row["color"]:
				missing(
					"Color", name, {"table": "fabric_calculations", "field": "color", "row": idx}, "Color",
					pantone=c.get("pantone_code", ""),
				)
			fabric_calculations.append(row)
		if not calc["gross_dzn"]:
			warnings.append("Could not estimate Gross/Dzn: enter it manually in Fabric Calculations.")

	return {
		"fields": fields,
		"tables": {"fabric_calculations": fabric_calculations},
		"base_size": base_size,
		"unresolved": list(unresolved.values()),
		"warnings": warnings,
	}


# --------------------------------------------------------------------------- #
# Frappe entry point
# --------------------------------------------------------------------------- #
def _read_pdf_pages(content):
	from pypdf import PdfReader

	reader = PdfReader(io.BytesIO(content))
	return [page.extract_text() or "" for page in reader.pages]


def _resolve(doctype, value):
	import frappe

	value = (value or "").strip()
	if not value:
		return None
	if frappe.db.exists(doctype, value):
		return value
	# case-insensitive match on name (MariaDB collation is case-insensitive)
	name = frappe.db.get_value(doctype, {"name": value}, "name")
	if name:
		return name
	if doctype == "Customer":
		return frappe.db.get_value("Customer", {"customer_name": value}, "name")
	if doctype == "Item":
		return frappe.db.get_value("Item", {"item_name": value, "disabled": 0}, "name")
	return None


try:
	import frappe

	_whitelist = frappe.whitelist()
except Exception:  # allows importing the parser without frappe (tests)
	_whitelist = lambda fn: fn


@_whitelist
def import_tech_pack(file_url, order_qty=0):
	import frappe
	from frappe import _

	if not file_url:
		frappe.throw(_("Attach a tech pack PDF first."))
	if not file_url.lower().split("?")[0].endswith(".pdf"):
		frappe.throw(_("Tech pack must be a PDF file."))

	file_doc = frappe.get_doc("File", {"file_url": file_url})
	try:
		pages = _read_pdf_pages(file_doc.get_content())
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Tech Pack Import")
		frappe.throw(_("Could not read the PDF. Is it a valid, non-scanned tech pack?"))

	data = parse_tech_pack_text(pages)
	if not (data["style_no"] or data["sizes"] or data["measurements"]):
		frappe.throw(_("No tech pack data found in this PDF."))

	return build_payload(data, order_qty=order_qty, resolve=_resolve)


def _create_master(row):
	"""Create one master record for the tech pack popup. Returns its name."""
	import frappe
	from frappe import _

	doctype, name = row.get("doctype"), (row.get("name") or "").strip()
	if not name:
		frappe.throw(_("Enter a name for the new {0}.").format(_(doctype)))
	existing = _resolve(doctype, name)
	if existing:
		return existing

	if doctype == "Customer":
		doc = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": name,
			"customer_type": "Company",
			"customer_group": frappe.db.get_single_value("Selling Settings", "customer_group")
			or frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
			or "All Customer Groups",
			"territory": frappe.db.get_single_value("Selling Settings", "territory")
			or frappe.db.get_value("Territory", {"is_group": 0}, "name")
			or "All Territories",
		})
	elif doctype == "Item":
		if not (row.get("item_group") and row.get("uom")):
			frappe.throw(_("Item Group and UOM are required to create Item {0}.").format(name))
		doc = frappe.get_doc({
			"doctype": "Item",
			"item_code": name,
			"item_name": (row.get("item_name") or name)[:140],
			"item_group": row["item_group"],
			"stock_uom": row["uom"],
			"is_stock_item": 1,
		})
	elif doctype == "Article":
		if not (row.get("item_group") and row.get("uom")):
			frappe.throw(_("Item Group and UOM are required to create Article {0}.").format(name))
		doc = frappe.get_doc({
			"doctype": "Article",
			"article_code": name,
			"article_name": row.get("article_name") or name,
			"article_description": row.get("article_description") or "",
			"gsm": row.get("gsm") or 0,
			"item_group": row["item_group"],
			"default_uom": row["uom"],
			"maintain_stock": 1,
		})
	elif doctype == "Color":
		doc = frappe.get_doc({"doctype": "Color", "color": row.get("color_code") or "#808080"})
		doc.insert(set_name=name)
		return doc.name
	else:
		# Style, Size, Product Type, Part ... are named from one field
		meta = frappe.get_meta(doctype)
		doc = frappe.new_doc(doctype)
		autoname = meta.autoname or ""
		if autoname.startswith("field:"):
			doc.set(autoname[len("field:"):], name)
		elif meta.title_field:
			doc.set(meta.title_field, name)
		if autoname.lower() == "prompt" or not autoname.startswith("field:"):
			doc.insert(set_name=name)
			return doc.name

	doc.insert()
	return doc.name


@_whitelist
def create_tech_pack_masters(rows):
	"""Create the masters ticked "Create New" in the tech pack popup.

	rows: [{key, doctype, name, item_group?, uom?, color_code?, ...}]
	Returns {key: created_name}. Uses the user's own create permissions.
	"""
	import json

	import frappe

	if isinstance(rows, str):
		rows = json.loads(rows)
	allowed = {"Customer", "Article", "Style", "Product Type", "Size", "Part", "Item", "Color"}
	created = {}
	for row in rows or []:
		if row.get("doctype") not in allowed:
			frappe.throw(frappe._("Cannot create {0} from a tech pack.").format(row.get("doctype")))
		created[row["key"]] = _create_master(row)
	return created
