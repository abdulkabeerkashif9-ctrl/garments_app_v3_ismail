import frappe

# Towel-related Sales Order fields are no longer used by this app (the
# Sales Order validate / on_submit hooks and Sales Order client script that
# filled them were removed). Removing them from the customization fixtures
# does not delete them from a site, so delete the Custom Field records here.
#
# Kept on purpose: custom_ab_qty, custom_b_qty_percent and custom_color on
# Sales Order Item - cut_to_pack_v2 defines and uses them too.
#
# Deleting a Custom Field removes it from the form; the database column and
# any values already saved in it are left in place.

TOWEL_FIELDS = {
	"Sales Order": ["custom_total_sets"],
	"Sales Order Item": [
		"custom_batch",
		"custom_greige_batch",
		"custom_pcs_per_pack",
		"custom_total_packs",
		"custom_pack_per_ctn",
		"custom_total_ctn",
		"custom_set",
		"custom_towel_costing_sheet",
		"custom_gsm",
	],
}


def execute():
	for doctype, fieldnames in TOWEL_FIELDS.items():
		for fieldname in fieldnames:
			name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname})
			if name:
				frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)
		frappe.clear_cache(doctype=doctype)
