import frappe


def execute():
	"""Drop the Tech Pack Size/Color/Measurement tables added by mistake.

	The tech pack import now fills only the existing Inquiry Cost Sheet
	Garment fields and its Fabric Calculations table.
	"""
	for doctype in ("Tech Pack Size", "Tech Pack Color", "Tech Pack Measurement"):
		if frappe.db.exists("DocType", doctype):
			frappe.delete_doc("DocType", doctype, ignore_permissions=True, force=True, ignore_missing=True)
	frappe.clear_cache(doctype="Inquiry Cost Sheet Garment")
