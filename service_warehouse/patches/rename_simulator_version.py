"""Migrate persisted Box version JSON without changing unrelated information."""

import json

import frappe


def rename_version(data):
	if not isinstance(data, dict):
		return data
	for old in ("mission_controller_version", "mc_version"):
		if old in data:
			if not data.get("simulator_version"):
				data["simulator_version"] = data[old]
			del data[old]
	return data


def execute():
	# box_image_information is virtual: ServerBox.onload derives it from this JSON.
	for doc in frappe.get_all("Server Box", fields=["name", "box_information"]):
		raw = doc.box_information
		if not raw:
			continue
		data = json.loads(raw) if isinstance(raw, str) else raw
		if not isinstance(data, dict) or not isinstance(data.get("image_versions"), dict):
			continue
		rename_version(data["image_versions"])
		updated = json.dumps(data)
		if updated != raw:
			frappe.db.set_value("Server Box", doc.name, "box_information", updated, update_modified=False)
