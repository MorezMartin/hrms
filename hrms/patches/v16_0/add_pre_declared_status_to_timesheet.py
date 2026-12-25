from hrms.hr.doctype.dpae.line_status import install_pre_declared_field


def execute():
	"""Add the technical ``pre_declared_status`` field to ``Timesheet``.

	Idempotent: ``create_custom_fields`` upserts the ``Custom Field`` record by
	``(dt, fieldname)``, so a second run updates the same row and never adds a
	duplicate, and a site that already carries it keeps its value. No network
	call, no ERPNext change, no secret read, and no column dropped.
	"""

	install_pre_declared_field()
