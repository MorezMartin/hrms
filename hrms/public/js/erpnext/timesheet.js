// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

//: DPAE actions are HR only. The form hides them for every other role and the
//: server checks the same roles again: nothing here is a permission.
const DPAE_ROLES = ["HR User", "HR Manager"];

function has_dpae_role() {
	// ``frappe.user.has_role`` accepts a list and answers for any of them.
	return !!frappe.user.has_role(DPAE_ROLES);
}

function dpae_line_label(row) {
	const parts = [row.activity_type, row.from_time, row.to_time].filter(Boolean);
	return parts.length ? parts.join(" · ") : row.name;
}

function create_dpae_draft(frm, timesheet_detail) {
	frappe.call({
		method: "hrms.hr.doctype.dpae.dpae.create_from_timesheet_detail",
		args: { timesheet_detail: timesheet_detail, timesheet: frm.doc.name },
		freeze: true,
		callback: (r) => {
			if (r.exc || !r.message || !r.message.name) {
				frappe.msgprint(
					__("Le brouillon DPAE n'a pas pu être créé : vérifiez les champs du brouillon.")
				);
				return;
			}
			frappe.set_route("Form", "DPAE", r.message.name);
		},
	});
}

function choose_dpae_line(frm) {
	const lines = (frm.doc.time_logs || []).filter((row) => row.name);
	if (!lines.length) {
		frappe.msgprint(__("Cette feuille de temps ne porte aucune ligne à déclarer."));
		return;
	}
	frappe.call({
		method: "hrms.hr.doctype.dpae.dpae.get_declarations",
		args: { timesheet_details: lines.map((row) => row.name) },
		callback: (r) => {
			if (r.exc) {
				// The server already showed the refusal: offer nothing on top of it.
				return;
			}
			const declarations = r.message || {};
			const open = lines.filter((row) => !declarations[row.name]);
			if (!open.length) {
				frappe.msgprint(__("Toutes les lignes de cette feuille de temps sont déjà déclarées."));
				return;
			}
			if (open.length === 1) {
				create_dpae_draft(frm, open[0].name);
				return;
			}
			frappe.prompt(
				[
					{
						fieldname: "timesheet_detail",
						label: __("Ligne de feuille de temps"),
						fieldtype: "Select",
						options: open.map((row) => ({ value: row.name, label: dpae_line_label(row) })),
						default: open[0].name,
						reqd: 1,
					},
				],
				(values) => create_dpae_draft(frm, values.timesheet_detail),
				__("Créer un brouillon DPAE"),
				__("Créer")
			);
		},
	});
}

frappe.ui.form.on("Timesheet", {
	refresh(frm) {
		if (frm.doc.docstatus === 1 && frappe.model.can_create("Salary Slip")) {
			if (!frm.doc.salary_slip && frm.doc.employee) {
				frm.add_custom_button(__("Create Salary Slip"), function () {
					frm.trigger("make_salary_slip");
				});
			}
		}

		if (has_dpae_role() && frm.doc.docstatus < 2 && (frm.doc.time_logs || []).length) {
			frm.add_custom_button(
				__("Brouillon DPAE"),
				() => choose_dpae_line(frm),
				__("Créer")
			);
		}
	},

	make_salary_slip: function (frm) {
		frappe.model.open_mapped_doc({
			method: "hrms.payroll.doctype.salary_slip.salary_slip.make_salary_slip_from_timesheet",
			frm: frm,
		});
	},
});
