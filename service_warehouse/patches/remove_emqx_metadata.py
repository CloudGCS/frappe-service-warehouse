"""Retire EMQX version keys in historical Server Box JSON (standalone patch)."""

import copy
import json
import logging

import frappe
from frappe.query_builder.functions import Lower
from pypika import Criterion

LOGGER = logging.getLogger(__name__)


def clean_json(raw):
	if not raw:
		return raw
	data = json.loads(raw) if isinstance(raw, str) else copy.deepcopy(raw)
	changed = False

	def visit(value):
		nonlocal changed
		if isinstance(value, dict):
			for key in list(value):
				if key.lower() == "emqx_version":
					del value[key]
					changed = True
				else:
					visit(value[key])
		elif isinstance(value, list):
			for item in value:
				visit(item)

	visit(data)
	return json.dumps(data, ensure_ascii=False) if changed else raw


def execute():
	if not frappe.db.exists("DocType", "Server Box"):
		return
	fields = ["box_information"]
	# Current box_image_information is virtual; some older sites retain a column.
	if frappe.db.has_column("Server Box", "box_image_information"):
		fields.append("box_image_information")
	cursor = None
	while True:
		table = frappe.qb.DocType("Server Box")
		query = (
			frappe.qb.from_(table)
			.select(table.name, *[table[field] for field in fields])
			.where(Criterion.any([Lower(table[field]).like("%emqx%") for field in fields]))
			.orderby(table.name)
			.limit(200)
		)
		if cursor is not None:
			query = query.where(table.name > cursor)
		rows = query.run(as_dict=True)
		if not rows:
			break
		for row in rows:
			updates = {}
			for field in fields:
				raw = row.get(field)
				try:
					updated = clean_json(raw)
				except (ValueError, TypeError):
					LOGGER.warning(
						"Skipped invalid JSON: doctype=Server Box name=%s field=%s", row.name, field
					)
					continue
				if updated != raw:
					updates[field] = updated
			if updates:
				frappe.db.set_value("Server Box", row.name, updates, update_modified=False)
		cursor = rows[-1].name
