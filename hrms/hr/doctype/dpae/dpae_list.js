// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt
/* eslint-disable */

//: The deposit is HR Manager / System Manager on the server, and so here: the
//: browser hides the action for every other role, the whitelisted endpoint
//: checks the same roles again. Nothing here is a permission.
const DPAE_CONFIRMATION_ROLES = ["HR Manager", "System Manager"];
const DPAE_STATUS_COLORS = {
	Brouillon: "orange",
	Validé: "green",
	Test: "blue",
	"Déclaré": "purple",
};

function can_confirm_dpae() {
	// ``frappe.user.has_role`` accepts a list and answers for any of them.
	return !!frappe.user.has_role(DPAE_CONFIRMATION_ROLES);
}

function dpae_text(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value));
}

function dpae_deposit_details(results) {
	return (results || [])
		.map((row) => {
			const name = dpae_text(row.dpae || "");
			const status = dpae_text(row.status || "");
			// The outcome is the server's word on what happened to that DPAE —
			// ``transport_required``, ``validation_required``,
			// ``reconciliation_required``, ``deposited``… — and it is shown for
			// each one, beside the stored status. A ``reconciliation_required``
			// is an operator decision, so nothing here offers to resend: no
			// button, no retry, no second call.
			const outcome = dpae_text(row.outcome || "");
			const motif = dpae_text(row.reason || "");
			const details = [status, outcome, motif].filter(Boolean).join(" — ");
			return `<li><b>${name}</b> — ${details}</li>`;
		})
		.join("");
}

function deposit_selected_dpae(listview) {
	const names = (listview.get_checked_items() || [])
		.map((row) => row.name)
		.filter(Boolean);
	if (!names.length) {
		frappe.msgprint(__("Sélectionnez au moins un DPAE."));
		return;
	}

	// Explicit confirmation before the call: a deposit is a hand-checked act.
	frappe.confirm(__("Déposer {0} DPAE en mode test ?", [names.length]), () => {
		// Only the names travel. The server re-reads every declaration, refuses a
		// status it did not store and rebuilds the test flow; no status, no proof
		// and no secret is sent, and none comes back.
		frappe.call({
			method: "hrms.hr.doctype.dpae.bulk.deposit_dpae_batch",
			args: { names: JSON.stringify(names) },
			freeze: true,
			callback: (r) => {
				if (r.exc || !r.message) {
					// The server already showed the refusal: offer nothing on top.
					return;
				}
				frappe.msgprint({
					title: __("Dépôt des DPAE sélectionnés"),
					indicator: "blue",
					message: `<ul>${dpae_deposit_details(r.message.results)}</ul>`,
				});
				// One status per DPAE was shown: reload the list with the real ones.
				listview.refresh();
			},
		});
	});
}

frappe.listview_settings["DPAE"] = {
	add_fields: ["status", "timesheet_detail", "employee_name"],
	get_indicator: function (doc) {
		const color = DPAE_STATUS_COLORS[doc.status] || "gray";
		return [__(doc.status || "DPAE"), color, `status,=,${doc.status}`];
	},
	onload: function (listview) {
		if (!can_confirm_dpae()) {
			return;
		}
		// The multi-selection deposit: ``get_checked_items`` returns the ticked
		// rows, which is the list ``call_for_selected_items`` posts, and the call
		// is kept explicit here because that helper neither asks for the
		// confirmation nor renders one status per DPAE.
		listview.page.add_action_item(__("Déposer les DPAE sélectionnés"), () =>
			deposit_selected_dpae(listview)
		);
	},
};
