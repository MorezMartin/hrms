// Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt
/* eslint-disable */

let n = [];

//: DPAE actions and DPAE status are HR only: the report is also open to sales
//: and accounts roles, which see the line and never the declaration.
const DPAE_ROLES = ["HR User", "HR Manager"];
const DPAE_STATUS_COLORS = {
	Brouillon: "orange",
	Validé: "green",
	Test: "blue",
	"Déclaré": "purple",
};

function has_dpae_role() {
	// ``frappe.user.has_role`` accepts a list and answers for any of them.
	return !!frappe.user.has_role(DPAE_ROLES);
}

function dpae_text(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value));
}

function dpae_name(value) {
	return String(value == null ? "" : value).replace(/[^\w./-]/g, "");
}

window.hrms = window.hrms || {};

window.hrms.open_dpae = function (name) {
	if (name) {
		frappe.set_route("Form", "DPAE", name);
	}
};

window.hrms.create_dpae_from_line = function (timesheet_detail) {
	if (!timesheet_detail) {
		return;
	}
	frappe.call({
		method: "hrms.hr.doctype.dpae.dpae.create_from_timesheet_detail",
		args: { timesheet_detail: timesheet_detail },
		freeze: true,
		callback: (r) => {
			if (r.exc || !r.message || !r.message.name) {
				frappe.msgprint(
					__("Le brouillon DPAE n'a pas pu être créé : vérifiez les champs du brouillon.")
				);
				return;
			}
			window.hrms.open_dpae(r.message.name);
		},
	});
};

window.hrms.create_dpae_period = function (start, end, report) {
	// The period is the one of the report filters and it selects the dates of the
	// Timesheets (start_date/end_date), not the dates of their lines.
	if (!start || !end) {
		frappe.msgprint(
			__("Renseignez les dates de début et de fin du rapport : la période porte sur les dates des feuilles de temps.")
		);
		return;
	}
	frappe.call({
		method: "hrms.hr.doctype.dpae.batch.create_dpae_batch",
		args: { start_date: start, end_date: end },
		freeze: true,
		callback: (r) => {
			if (r.exc || !r.message) {
				// The server already showed the refusal: offer nothing on top of it.
				return;
			}
			window.hrms.show_dpae_batch(__("DPAE de la période"), r.message);
			if (report && report.refresh) {
				// The declarations changed: refresh so the new statuses show.
				report.refresh();
			}
		},
	});
};

window.hrms.show_dpae_batch = function (title, message) {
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
};

frappe.query_reports["Sales Order HR"] = {
	"filters": [
		{
			fieldname: 'start',
			label: __('Start'),
			fieldtype: 'Date',
			reqd: '1',
		},
		{
			fieldname: 'end',
			label: __('End'),
			fieldtype: 'Date',
			reqd: '1',
		},
		{
			fieldname: 'items',
			label: __('Items'),
			fieldtype: 'MultiSelectList',
			options: 'Item',
			get_data: function(txt) {
				frappe.call({
					type: 'GET',
					method: 'hrms.hr.report.sales_order_hr.sales_order_hr.get_working_items',
					callback: (data) => {n = data.message},
					freeze: true,
				});
				return frappe.db.get_link_options('Item', txt, {name: ['in', n]})
			}
		},
		{
			fieldname: 'activity_type',
			label: __('Activity Type'),
			fieldtype: 'MultiSelectList',
			options: 'Activity Type',
			get_data: function(txt) {
				return frappe.db.get_link_options('Activity Type', txt)
			}
		},
	],
	onload: function (report) {
		// HR only: the report is also open to sales and accounts roles, which must
		// not learn that a payroll declaration exists.
		if (!has_dpae_role()) {
			return;
		}
		report.page.add_inner_button(__("Créer les DPAE de la période"), () => {
			const values = report.get_values();
			window.hrms.create_dpae_period(values.start, values.end, report);
		});
	},
	formatter:function (value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);

		if (column.id == 'qty_needed' && value > 0) {
			value = "<div style='font-weight:bold'>" + value + "</div>";
		};
		if (column.id == 'shift_requests') {
			if (value != "") {
				let v = $(value)[0];

			if (parseInt(v.getAttribute('data-value')) > 0) {
				v.setAttribute("style", "font-weight: bold");
				value = v.outerHTML;
			};
				frappe.call({
					method: 'frappe.client.get_value',
					args: {
						'doctype': 'Shift Request',
						'filters': {'name': v.getAttribute('data-value')},
						'fieldname': 'status'
					},
					async: false,
					callback : (r) => {
						if (r.message.status == 'Draft') {
							v.setAttribute("style", "background-color:orange")
						}
						else if (r.message.status == 'Rejected') {
							v.setAttribute("style", "background-color:red")
						}
						else if (r.message.status == 'Approved') {
							v.setAttribute("style", "background-color:green")
						}
					}
				})
				value = v.outerHTML;
			};
		};
		if (column.id == 'shift_assignments') {
			if (value > 0) {
				value = "<div style='font-weight:bold'>" + value + "</div>";
			}
			if (value != "") {
				let v = $(value)[0];

			if (parseInt(v.getAttribute('data-value')) > 0) {
				v.setAttribute("style", "font-weight: bold");
				value = v.outerHTML;
			};
				frappe.call({
					method: 'frappe.client.get_value',
					args: {
						'doctype': 'Shift Assignment',
						'filters': {'name': v.getAttribute('data-value')},
						'fieldname': 'sales_order'
					},
					async: false,
					callback : (r) => {
						console.log(r.message.sales_order);
						if ((r.message.sales_order != "" ) && (r.message.sales_order != null) && (typeof r.message.sales_order != 'undefined')) {
							v.setAttribute("style", "background-color:green")
						}
						else if (typeof r.message.sales_order != 'undefined') {
							v.setAttribute("style", "background-color:orange")
						}
					}
				})
				value = v.outerHTML;
			};
		};
		if (column.id == 'timesheets') {
			if (value > 0) {
				value = "<div style='font-weight:bold'>" + value + "</div>";
			}
			if (value != "") {
				let v = $(value)[0];

			if (parseInt(v.getAttribute('data-value')) > 0) {
				v.setAttribute("style", "font-weight: bold");
				value = v.outerHTML;
			};
				frappe.call({
					method: 'frappe.client.get_value',
					args: {
						'doctype': 'Timesheet',
						'filters': {'name': v.getAttribute('data-value')},
						'fieldname': 'status'
					},
					async: false,
					callback : (r) => {
						if (r.message.status == 'Draft') {
							v.setAttribute("style", "background-color:red")
						}
						else if (r.message.status == 'Sent') {
							v.setAttribute("style", "background-color:orange")
						}
						else if (r.message.status == 'Declared') {
							v.setAttribute("style", "background-color:green")
						}
					}
				})
				value = v.outerHTML;
			};
		};
			// data is the whole report row; row is its index in the data table.
		// ``declaration_status`` is the status of the DPAE document itself; the
		// generic ``line_status`` of the line is another column and is not coloured.
		if (column.id == 'declaration_status') {
			const status = data && data.declaration_status;
			if (!status || !has_dpae_role()) {
				return "";
			}
			return `<span class="indicator-pill ${DPAE_STATUS_COLORS[status] || "gray"}">${dpae_text(status)}</span>`;
		};
		if (column.id == 'dpae') {
			const timesheet_detail = data && data.timesheet_detail;
			if (!timesheet_detail || !has_dpae_role()) {
				return "";
			}
			if (data.dpae) {
				return `<button class="btn btn-xs btn-default" onclick="window.hrms.open_dpae('${dpae_name(data.dpae)}')">${dpae_text(data.dpae)}</button>`;
			}
			return `<button class="btn btn-xs btn-default" onclick="window.hrms.create_dpae_from_line('${dpae_name(timesheet_detail)}')">${dpae_text(__("Créer"))}</button>`;
		};
return value;
	}
};
