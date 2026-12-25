// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

//: DPAE actions are HR only. The form hides them for every other role and the
//: server checks the same roles again: nothing here is a permission.
const DPAE_ROLES = ["HR User", "HR Manager"];

function has_dpae_role() {
	// ``frappe.user.has_role`` accepts a list and answers for any of them.
	return !!frappe.user.has_role(DPAE_ROLES);
}

function dpae_text(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value));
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

function create_dpae_sheet_batch(frm) {
	// The whole sheet, in one server call: the endpoint selects its own eligible
	// lines, skips the ones already covered and answers one motif per refusal.
	frappe.call({
		method: "hrms.hr.doctype.dpae.batch.create_dpae_batch",
		args: { timesheet: frm.doc.name },
		freeze: true,
		callback: (r) => {
			if (r.exc || !r.message) {
				// The server already showed the refusal: offer nothing on top of it.
				return;
			}
			show_dpae_batch(__("DPAE de la feuille"), r.message);
			// The declarations changed: reload so the line statuses show.
			frm.reload_doc();
		},
	});
}

function show_dpae_batch(title, message) {
	// Counters and motifs only: the server sends no identifier of its own.
	const created = (message.created || []).length;
	const skipped = (message.skipped || []).length;
	const errors = (message.errors || []).length;
	const lines = [...(message.created || []), ...(message.skipped || []), ...(message.errors || [])]
		.map((row) => {
			const label = dpae_text(row.timesheet_detail || row.dpae || "");
			const motif = dpae_text(row.reason || row.dpae || "");
			return `<li>${label} — ${motif}</li>`;
		})
		.join("");
	frappe.msgprint({
		title: title,
		indicator: errors ? "orange" : "green",
		message:
			__("Créés : {0} · ignorés : {1} · refusés : {2}", [created, skipped, errors]) +
			(lines ? `<ul>${lines}</ul>` : ""),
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
			frm.add_custom_button(
				__("Créer les DPAE de la feuille"),
				() => create_dpae_sheet_batch(frm),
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
