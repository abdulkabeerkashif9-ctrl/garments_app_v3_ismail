"""Import a buyer tech pack (PDF) into Inquiry Cost Sheet Garment.

The parser targets the bonprix "Export_<style>_<id>.pdf" layout:
  p1  style header, brand/department, construction details
  p2  size range with size ratios, washing instructions, colour table
  p3  material data (fabric quality, composition, fabric type, GSM)
  p7+ sketch / measurement pages (season, description, measures table)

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
	"""Map parsed data onto ICSG fields / child tables.

	`resolve(doctype, value)` returns an existing record name or None.
	"""
	resolve = resolve or (lambda doctype, value: None)
	order_qty = _num(order_qty)
	base_size = pick_base_size(data)
	material = data["materials"][0] if data["materials"] else {}
	warnings = []

	fields = {
		"product_name": data["style_name"] or data["description"],
		"product_description": data["description"] or data["item_description"],
		"season": data["season"],
		"pdm_key": data["style_no"],
		"tp_brand": data["brand"],
		"tp_department": data["department"],
		"tp_negotiation_round": data["negotiation_round"],
		"tp_product_manager": data["product_manager"],
		"tp_buyer_item_no": data["buyer_item_no"],
		"tp_based_on": data["based_on"],
		"tp_fabric_quality": material.get("fabric_quality", ""),
		"tp_composition": material.get("composition", ""),
		"tp_fabric_type": material.get("fabric_type", ""),
		"tp_gsm": material.get("gsm", 0),
		"tp_base_size": base_size,
		"tp_washing_instructions": data["washing_instructions"],
		"tp_construction_details": data["construction_details"],
		"tp_fabric_construction": material.get("construction", ""),
	}

	buyer = resolve("Customer", data["brand"])
	if buyer:
		fields["buyer_name"] = buyer
	elif data["brand"]:
		warnings.append(f"Customer '{data['brand']}' not found, buyer not set.")

	for candidate in (data["style_name"], data["description"]):
		product = resolve("Product Type", candidate)
		if product:
			fields["product"] = product
			break

	size_names = [s["size"] for s in data["sizes"]]
	if size_names:
		size_range = resolve("Size", f"{size_names[0]}-{size_names[-1]}") or resolve(
			"Size", " - ".join([size_names[0], size_names[-1]])
		)
		if size_range:
			fields["size_range"] = size_range

	sizes = [
		{
			"size": s["size"],
			"size_label": s.get("size_label", ""),
			"ratio": s.get("ratio", 0),
			"qty": round(order_qty * (s.get("ratio") or 0) / 100) if order_qty else 0,
		}
		for s in data["sizes"]
	]

	colors = []
	for c in data["colors"]:
		row = dict(c)
		row["is_body_color"] = 1 if "body" in (c.get("remark") or "").lower() else 0
		row["color"] = resolve("Color", c["color_name"]) or ""
		if not row["color"]:
			warnings.append(f"Color '{c['color_name']}' not found in Color master.")
		colors.append(row)

	measurements = [
		{
			"code": r["code"],
			"description": r["description"],
			"tolerance": r["tolerance"],
			"base_size_value": r["values"].get(base_size, 0),
			"size_values": ", ".join(f"{k}: {v:g}" for k, v in r["values"].items()),
		}
		for r in data["measurements"]
	]

	fabric_calculations = []
	if data["measurements"] or material:
		calc = fabric_consumption(data, base_size)
		part = resolve("Part", material.get("component") == "shell" and "Body" or material.get("component", ""))
		part = part or resolve("Part", "Body")
		# Colours remarked "Body" are the fabric colours; the rest are print/trim
		# colours. Without any "Body" remark every colour is treated as a fabric colour.
		fabric_colors = [c for c in colors if "body" in (c.get("remark") or "").lower()]
		for c in fabric_colors or colors or [{"color": ""}]:
			row = dict(calc)
			row["color"] = c.get("color") or ""
			row["part"] = part or ""
			fabric_calculations.append(row)
		if not calc["gross_dzn"]:
			warnings.append("Could not estimate Gross/Dzn: enter it manually in Fabric Calculations.")

	return {
		"fields": fields,
		"tables": {
			"tech_pack_sizes": sizes,
			"tech_pack_colors": colors,
			"tech_pack_measurements": measurements,
			"fabric_calculations": fabric_calculations,
		},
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
