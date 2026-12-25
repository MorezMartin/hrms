#!/usr/bin/env node
// License: GNU General Public License v3. See license.txt

// Run one real Frappe asset against a mock of the desk API.
//
// The forge has no bench, so ``node --check`` alone would only prove the files
// parse. This runner loads the script the browser would load, gives it the few
// ``frappe`` entry points it calls, triggers the button it registers and prints
// what it did as JSON: the method called, the arguments, the messages, the
// confirmations and the refreshes. The Python suite asserts on that JSON.
//
// Usage:
//   node dpae_asset_runner.js <sheet|report|list> ['{"roles": [...], ...}']
//
// Nothing here reaches the network, and nothing here is a Frappe permission.

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ASSETS = {
	sheet: "hrms/public/js/erpnext/timesheet.js",
	report: "hrms/hr/report/sales_order_hr/sales_order_hr.js",
	list: "hrms/hr/doctype/dpae/dpae_list.js",
};

//: ``.../hrms/hr/doctype/dpae/tests/js`` → the application root.
const REPO_ROOT = path.resolve(__dirname, "..", "..", "..", "..", "..", "..");

const DEFAULT_ANSWER = {
	message: {
		created: [
			{ timesheet_detail: "dpae-line-0001", dpae: "DPAE-2026-00001", status: "Brouillon" },
		],
		skipped: [
			{
				timesheet_detail: "dpae-line-0002",
				dpae: "DPAE-2026-00002",
				reason: "DPAE-2026-00002 couvre déjà cette ligne",
			},
		],
		errors: [{ timesheet_detail: "dpae-line-0003", reason: "<script>alert(1)</script>" }],
	},
};

const DEFAULT_DEPOSIT_ANSWER = {
	message: {
		results: [
			{ dpae: "DPAE-2026-00001", outcome: "deposited", status: "Déclaré" },
			{ dpae: "DPAE-2026-00002", outcome: "refused", status: "Validé", reason: "réponse refusée" },
		],
	},
};

function fail(message) {
	process.stderr.write(String(message) + "\n");
	process.exit(1);
}

function makeMocks(config) {
	const calls = [];
	const msgprints = [];
	const confirms = [];
	const routes = [];
	const prompts = [];
	const mapping = [];
	const logs = [];
	const handlers = {};
	const listSettings = {};
	const reports = {};
	const roles = config.roles || ["HR Manager"];
	const answer = config.answer || DEFAULT_ANSWER;

	const frappe = {
		call(args) {
			calls.push({
				method: args.method,
				args: args.args === undefined ? null : args.args,
				keys: Object.keys(args.args || {}).sort(),
				freeze: !!args.freeze,
			});
			if (typeof args.callback === "function") {
				args.callback(answer);
			}
			return Promise.resolve(answer);
		},
		msgprint(arg) {
			msgprints.push(typeof arg === "string" ? { message: arg } : arg);
		},
		confirm(message, onYes) {
			confirms.push({ message: message });
			if (typeof onYes === "function") {
				onYes();
			}
		},
		prompt(fields, callback, title, button) {
			prompts.push({ fields: fields, title: title, button: button });
		},
		set_route(...args) {
			routes.push(args);
		},
		xcall() {
			return Promise.resolve(null);
		},
		show_alert(arg) {
			msgprints.push(typeof arg === "string" ? { message: arg } : arg);
		},
		user: {
			has_role(wanted) {
				const list = Array.isArray(wanted) ? wanted : [wanted];
				return list.some((role) => roles.includes(role));
			},
		},
		utils: {
			escape_html(value) {
				return String(value == null ? "" : value)
					.replace(/&/g, "&amp;")
					.replace(/</g, "&lt;")
					.replace(/>/g, "&gt;")
					.replace(/"/g, "&quot;")
					.replace(/'/g, "&#39;");
			},
		},
		db: {
			get_link_options() {
				return Promise.resolve([]);
			},
			get_value() {},
			get_list() {
				return Promise.resolve([]);
			},
			get_single_value() {
				return Promise.resolve(null);
			},
		},
		model: {
			can_create() {
				return true;
			},
			open_mapped_doc(args) {
				mapping.push({ method: args.method });
			},
		},
		datetime: {
			now_datetime() {
				return "2026-12-01 09:00:00";
			},
		},
		perm: { has_perm() { return true; } },
		ui: {
			form: {
				on(doctype, definition) {
					handlers[doctype] = definition;
				},
			},
		},
		listview_settings: listSettings,
		query_reports: reports,
	};

	return {
		frappe,
		roles,
		answer,
		calls,
		msgprints,
		confirms,
		routes,
		prompts,
		mapping,
		logs,
		handlers,
		listSettings,
		reports,
	};
}

function buildContext(mocks) {
	const sandbox = {
		frappe: mocks.frappe,
		__: (text, args) => {
			let out = String(text);
			if (Array.isArray(args)) {
				args.forEach((value, index) => {
					out = out.split(`{${index}}`).join(String(value));
				});
			}
			return out;
		},
		console: {
			log: (...parts) => mocks.logs.push(parts.join(" ")),
			error: (...parts) => mocks.logs.push(parts.join(" ")),
			warn: (...parts) => mocks.logs.push(parts.join(" ")),
		},
		setTimeout: (fn) => fn(),
		clearTimeout: () => {},
		// The report formatter uses jQuery, but never at load time; a stub keeps
		// the script loadable without a DOM.
		$: () => ({ 0: { getAttribute: () => "0", setAttribute: () => {}, outerHTML: "" } }),
	};
	sandbox.window = sandbox;
	sandbox.globalThis = sandbox;
	vm.createContext(sandbox);
	return sandbox;
}

function loadAsset(scenario, sandbox) {
	const rel = ASSETS[scenario];
	if (!rel) {
		fail(`unknown scenario ${scenario}`);
	}
	const file = path.join(REPO_ROOT, rel);
	const source = fs.readFileSync(file, "utf8");
	vm.runInContext(source, sandbox, { filename: file });
	return source;
}

function scenarioSheet(mocks, config) {
	const form = mocks.handlers["Timesheet"];
	if (!form || typeof form.refresh !== "function") {
		fail("the Timesheet form was not registered");
	}

	const docstatus = config.docstatus === undefined ? 1 : config.docstatus;
	const lineCount = config.lines === undefined ? 1 : config.lines;
	const time_logs = [];
	for (let index = 0; index < lineCount; index += 1) {
		time_logs.push({
			name: `dpae-line-000${index + 1}`,
			activity_type: "Développement",
			from_time: "2026-12-01 09:00:00",
			to_time: "2026-12-01 11:00:00",
		});
	}

	const buttons = [];
	const reloads = 0;
	const frm = {
		doc: {
			name: config.timesheet || "TS-DPAE-0001",
			docstatus: docstatus,
			employee: "EMP-FICTIF-0001",
			salary_slip: null,
			time_logs: time_logs,
		},
		add_custom_button(label, action, group) {
			buttons.push({ label: label, group: group, action: action });
		},
		trigger() {},
		reload_doc() {
			frm.reloads += 1;
		},
		reloads: 0,
	};

	form.refresh(frm);
	const labels = buttons.map((button) => button.label);
	const button = buttons.find((item) => item.label === "Créer les DPAE de la feuille");
	if (button) {
		button.action();
	}
	return { buttons: labels, fired: !!button, reloads: frm.reloads };
}

function scenarioReport(mocks, config) {
	const report = mocks.reports["Sales Order HR"];
	if (!report || typeof report.onload !== "function") {
		fail("the Sales Order HR report was not registered");
	}

	const buttons = [];
	let refreshes = 0;
	const view = {
		get_values() {
			return {
				start: config.start === undefined ? "2026-12-01" : config.start,
				end: config.end === undefined ? "2026-12-31" : config.end,
			};
		},
		refresh() {
			refreshes += 1;
		},
		page: {
			add_inner_button(label, action) {
				buttons.push({ label: label, action: action });
			},
			add_action_item(label, action) {
				buttons.push({ label: label, action: action });
			},
		},
	};

	report.onload(view);
	const labels = buttons.map((button) => button.label);
	const button = buttons.find((item) => item.label === "Créer les DPAE de la période");
	if (button) {
		button.action();
	}
	return { buttons: labels, fired: !!button, refreshes: refreshes };
}

function scenarioList(mocks, config) {
	const settings = mocks.listSettings["DPAE"];
	if (!settings || typeof settings.onload !== "function") {
		fail("the DPAE list settings were not registered");
	}

	const items = [];
	let refreshes = 0;
	const checked = (config.checked || ["DPAE-2026-00001", "DPAE-2026-00002"]).map((name) => ({
		name: name,
	}));
	const listview = {
		get_checked_items() {
			return checked;
		},
		page: {
			add_action_item(label, action) {
				items.push({ label: label, action: action });
			},
			add_inner_button(label, action) {
				items.push({ label: label, action: action });
			},
		},
		refresh() {
			refreshes += 1;
		},
	};

	settings.onload(listview);
	const labels = items.map((item) => item.label);
	const item = items.find((entry) => entry.label === "Déposer les DPAE sélectionnés");
	if (item) {
		item.action();
	}
	return {
		buttons: labels,
		fired: !!item,
		refreshes: refreshes,
		add_fields: settings.add_fields || null,
	};
}

function main() {
	const scenario = process.argv[2];
	const config = process.argv[3] ? JSON.parse(process.argv[3]) : {};
	if (config.answer === undefined && scenario === "list") {
		config.answer = DEFAULT_DEPOSIT_ANSWER;
	}

	const mocks = makeMocks(config);
	const sandbox = buildContext(mocks);
	const source = loadAsset(scenario, sandbox);

	let result;
	if (scenario === "sheet") {
		result = scenarioSheet(mocks, config);
	} else if (scenario === "report") {
		result = scenarioReport(mocks, config);
	} else {
		result = scenarioList(mocks, config);
	}

	const output = {
		scenario: scenario,
		calls: mocks.calls,
		msgprints: mocks.msgprints,
		confirms: mocks.confirms,
		routes: mocks.routes,
		prompts: mocks.prompts.map((prompt) => prompt.title),
		logs: mocks.logs,
		mentions_batch_module: /dpae\.batch\b/.test(source),
		result: result,
	};
	process.stdout.write(JSON.stringify(output));
}

main();
