from hrms.hr.doctype.dpae.line_status import (
	backfill_detail_statuses,
	install_custom_field,
)


def execute():
	"""Add ``status`` to ``Timesheet Detail`` and initialise existing lines.

	Idempotent: ``create_custom_fields`` upserts the ``Custom Field`` record, and
	the backfill only writes the lines whose status differs from the one their
	sheet and their declaration give them. No network call, no ERPNext change, no
	secret read, and no column dropped: a site that already carried the former
	line-status field keeps it in place, unused.
	"""

	install_custom_field()
	backfill_detail_statuses()
