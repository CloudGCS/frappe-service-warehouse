import json
import re
import zipfile
from io import BytesIO

import frappe
from frappe.utils.file_manager import save_file

from service_warehouse.service_warehouse.doctype.tenant.tenant import get_session_tenant
from service_warehouse.utils.api_utils import APIResponse


PS_PLUGIN_EXTENSION_TYPE = "PS Plugin"
MC_PLUGIN_EXTENSION_TYPE = "MC Plugin"
REQUIRED_METADATA_FIELDS = (
	"extension_code",
	"title",
	"library_name",
	"build_file",
	"major",
	"minor",
)
MC_REQUIRED_METADATA_FIELDS = (
	"extension_code",
	"title",
	"major",
	"minor",
	"library_name",
	"manifest_yaml",
	"simulator_file",
	"artifact_uri",
	"artifact_sha256",
	"sandbox_policy",
)
SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")


def _get_session_tenant():
	tenant = get_session_tenant()
	if not tenant:
		return None, APIResponse.failed(message="You are not a tenant.", status_code=403)
	if not tenant.service_provider or not frappe.db.exists("Service Provider", tenant.service_provider):
		return None, APIResponse.failed(
			message="You are not a valid tenant with a defined service provider.", status_code=403
		)
	return tenant, None


def _resolve_service_provider(metadata, tenant):
	requested = metadata.get("service_provider")
	if requested is None or requested == "":
		return tenant.service_provider, False, None
	if not isinstance(requested, str):
		return None, False, APIResponse.failed(message="service_provider must be a string.", status_code=400)

	requested = requested.strip()
	if not requested:
		return tenant.service_provider, False, None
	if requested == tenant.service_provider:
		return requested, False, None
	if tenant.tenant_code != "HOST":
		return None, False, APIResponse.failed(
			message="You are not allowed to publish for another service provider.",
			status_code=403,
		)
	if not frappe.db.exists("Service Provider", requested):
		return None, False, APIResponse.failed(
			message=f"Service Provider '{requested}' does not exist.",
			status_code=400,
		)
	return requested, True, None


def _get_metadata(required_fields=None):
	raw = frappe.form_dict.get("metadata")
	if not raw:
		return None, APIResponse.failed(message="metadata is required.", status_code=400)

	try:
		metadata = frappe.parse_json(raw)
	except Exception:
		return None, APIResponse.failed(message="metadata must be valid JSON.", status_code=400)

	if not isinstance(metadata, dict):
		return None, APIResponse.failed(message="metadata must be a JSON object.", status_code=400)

	if required_fields is None:
		required_fields = REQUIRED_METADATA_FIELDS

	missing = [
		fieldname
		for fieldname in required_fields
		if metadata.get(fieldname) is None or str(metadata.get(fieldname)).strip() == ""
	]
	if missing:
		return None, APIResponse.failed(
			message="Missing metadata fields: " + ", ".join(missing), status_code=400
		)

	return metadata, None


def _get_uploaded_file(fieldname):
	request = getattr(frappe, "request", None)
	files = getattr(request, "files", None) if request else None
	upload = files.get(fieldname) if files else None
	if not upload:
		return None, APIResponse.failed(message=f"{fieldname} upload is required.", status_code=400)

	stream = getattr(upload, "stream", None)
	content = stream.read() if stream else upload.read()
	if not content:
		return None, APIResponse.failed(message=f"{fieldname} upload is empty.", status_code=400)

	return content, None


def _get_build_file_upload():
	return _get_uploaded_file("build_file")


def _validate_zip_upload(filename, content):
	if not str(filename).lower().endswith(".zip"):
		return APIResponse.failed(message="simulator_file must be a .zip file.", status_code=400)
	if not zipfile.is_zipfile(BytesIO(content)):
		return APIResponse.failed(message="simulator_file must be a valid zip archive.", status_code=400)
	return None


def _get_boolean(value):
	if isinstance(value, bool):
		return value, None
	if value is None or value == "":
		return False, None
	if str(value).strip().lower() in {"1", "true", "yes"}:
		return True, None
	if str(value).strip().lower() in {"0", "false", "no"}:
		return False, None
	return None, APIResponse.failed(message="is_background_plugin must be a boolean value.", status_code=400)


def _parse_config(value):
	if value is None or value == "":
		return "{}", None
	if isinstance(value, dict):
		return json.dumps(value), None
	if isinstance(value, str):
		try:
			parsed = frappe.parse_json(value)
		except Exception:
			return None, APIResponse.failed(message="config must be valid JSON.", status_code=400)
		if not isinstance(parsed, dict):
			return None, APIResponse.failed(message="config must be a JSON object.", status_code=400)
		return json.dumps(parsed), None
	return None, APIResponse.failed(message="config must be a JSON object.", status_code=400)


def _parse_sandbox_policy(value):
	if isinstance(value, dict):
		return json.dumps(value), None
	if isinstance(value, str):
		try:
			parsed = frappe.parse_json(value)
		except Exception:
			return None, APIResponse.failed(message="sandbox_policy must be valid JSON.", status_code=400)
		if not isinstance(parsed, dict):
			return None, APIResponse.failed(message="sandbox_policy must be a JSON object.", status_code=400)
		return json.dumps(parsed), None
	return None, APIResponse.failed(message="sandbox_policy must be a JSON object.", status_code=400)


def _parse_sha256(value):
	digest = str(value).strip().lower()
	if not SHA256_PATTERN.fullmatch(digest):
		return None, APIResponse.failed(message="artifact_sha256 must be a SHA-256 digest.", status_code=400)
	return digest, None


def _parse_version_part(value, fieldname):
	try:
		parsed = int(value)
	except (TypeError, ValueError):
		return None, APIResponse.failed(message=f"{fieldname} must be an integer.", status_code=400)
	if parsed < 0:
		return None, APIResponse.failed(message=f"{fieldname} must be non-negative.", status_code=400)
	return parsed, None


@frappe.whitelist()
def create_ps_plugin():
	"""Create a PS Plugin Service Extension for the caller's tenant service provider.

	HOST tenants may set metadata.service_provider to publish for another existing provider.
	"""
	metadata, error = _get_metadata()
	if error:
		return error

	tenant, error = _get_session_tenant()
	if error:
		return error

	service_provider, explicit_provider, error = _resolve_service_provider(metadata, tenant)
	if error:
		return error

	extension_code = str(metadata["extension_code"]).strip()
	title = str(metadata["title"]).strip()
	library_name = str(metadata["library_name"]).strip()
	build_file_name = str(metadata["build_file"]).strip()
	description = str(metadata.get("description") or "")

	if "_" in extension_code:
		return APIResponse.failed(message="extension_code cannot contain underscore.", status_code=400)

	major, error = _parse_version_part(metadata["major"], "major")
	if error:
		return error
	minor, error = _parse_version_part(metadata["minor"], "minor")
	if error:
		return error

	is_background_plugin, error = _get_boolean(metadata.get("is_background_plugin"))
	if error:
		return error

	config, error = _parse_config(metadata.get("config"))
	if error:
		return error

	existing_name = frappe.db.exists(
		"Service Extension",
		{
			"service_provider": service_provider,
			"library_name": library_name,
			"extension_type": PS_PLUGIN_EXTENSION_TYPE,
			"major": major,
			"minor": minor,
		},
	)
	if existing_name:
		existing = frappe.get_doc("Service Extension", existing_name)
		return APIResponse.success(
			data=_plugin_response_data(existing, build_file_name, skipped=True),
			message="PS Plugin already exists; skipped without update.",
		)

	upload_bytes, error = _get_build_file_upload()
	if error:
		return error

	doc = frappe.get_doc(
		{
			"doctype": "Service Extension",
			"extension_code": extension_code,
			"title": title,
			"service_provider": service_provider,
			"extension_type": PS_PLUGIN_EXTENSION_TYPE,
			"library_name": library_name,
			"major": major,
			"minor": minor,
			"description": description,
			"is_background_plugin": 1 if is_background_plugin else 0,
			"config": config,
		}
	)
	if explicit_provider:
		doc.flags.explicit_service_provider = True

	try:
		doc.insert(ignore_permissions=True)
	except frappe.ValidationError as err:
		return APIResponse.failed(message=str(err), status_code=400)

	file_doc = save_file(
		build_file_name,
		upload_bytes,
		doc.doctype,
		doc.name,
		is_private=0,
		df="file",
	)
	doc.reload()
	doc.file = file_doc.file_url
	try:
		doc.save(ignore_permissions=True)
	except frappe.ValidationError as err:
		return APIResponse.failed(message=str(err), status_code=400)

	return APIResponse.success(
		data=_plugin_response_data(doc, build_file_name, skipped=False),
		message="PS Plugin created successfully.",
	)


def _plugin_response_data(doc, build_file_name, skipped=False):
	return {
		"name": doc.name,
		"service_provider": doc.service_provider,
		"extension_code": doc.extension_code,
		"title": doc.title,
		"library_name": doc.library_name,
		"build_file": build_file_name,
		"file": doc.file,
		"major": doc.major,
		"minor": doc.minor,
		"is_background_plugin": bool(doc.is_background_plugin),
		"config": frappe.parse_json(doc.config or "{}"),
		"description": doc.description or "",
		"skipped": skipped,
	}


@frappe.whitelist()
def create_mc_plugin():
	"""Create an MC Plugin Service Extension for the caller's tenant service provider.

	HOST tenants may set metadata.service_provider to publish for another existing provider.
	simulator_file is the zip filename in metadata and the multipart upload field.
	sandbox_policy is stored on Sandbox Policy (sandbox_policy_json).
	"""
	metadata, error = _get_metadata(MC_REQUIRED_METADATA_FIELDS)
	if error:
		return error

	tenant, error = _get_session_tenant()
	if error:
		return error

	service_provider, explicit_provider, error = _resolve_service_provider(metadata, tenant)
	if error:
		return error

	extension_code = str(metadata["extension_code"]).strip()
	title = str(metadata["title"]).strip()
	library_name = str(metadata["library_name"]).strip()
	simulator_file_name = str(metadata["simulator_file"]).strip()
	artifact_uri = str(metadata["artifact_uri"]).strip()
	description = str(metadata.get("description") or "")
	manifest_yaml = metadata["manifest_yaml"]

	if "_" in extension_code:
		return APIResponse.failed(message="extension_code cannot contain underscore.", status_code=400)
	if "is_background_plugin" in metadata:
		return APIResponse.failed(
			message="is_background_plugin is not allowed for an MC Plugin.", status_code=400
		)
	if not isinstance(manifest_yaml, str) or not manifest_yaml.strip():
		return APIResponse.failed(message="manifest_yaml must be a YAML string.", status_code=400)
	if len(artifact_uri) > 500:
		return APIResponse.failed(message="artifact_uri must be at most 500 characters.", status_code=400)

	manifest_yaml = manifest_yaml.strip()

	major, error = _parse_version_part(metadata["major"], "major")
	if error:
		return error
	minor, error = _parse_version_part(metadata["minor"], "minor")
	if error:
		return error

	artifact_sha256, error = _parse_sha256(metadata["artifact_sha256"])
	if error:
		return error

	sandbox_policy, error = _parse_sandbox_policy(metadata["sandbox_policy"])
	if error:
		return error

	config, error = _parse_config(metadata.get("config"))
	if error:
		return error

	existing_name = frappe.db.exists(
		"Service Extension",
		{
			"service_provider": service_provider,
			"library_name": library_name,
			"extension_type": MC_PLUGIN_EXTENSION_TYPE,
			"major": major,
			"minor": minor,
		},
	)
	if existing_name:
		existing = frappe.get_doc("Service Extension", existing_name)
		return APIResponse.success(
			data=_mc_plugin_response_data(existing, simulator_file_name, skipped=True),
			message="MC Plugin already exists; skipped without update.",
		)

	upload_bytes, error = _get_uploaded_file("simulator_file")
	if error:
		return error

	error = _validate_zip_upload(simulator_file_name, upload_bytes)
	if error:
		return error

	doc = frappe.get_doc(
		{
			"doctype": "Service Extension",
			"extension_code": extension_code,
			"title": title,
			"service_provider": service_provider,
			"extension_type": MC_PLUGIN_EXTENSION_TYPE,
			"library_name": library_name,
			"major": major,
			"minor": minor,
			"description": description,
			"config": config,
			"manifest_yaml": manifest_yaml,
			"artifact_uri": artifact_uri,
			"artifact_sha256": artifact_sha256,
			"sandbox_policy_json": sandbox_policy,
		}
	)
	if explicit_provider:
		doc.flags.explicit_service_provider = True

	try:
		doc.insert(ignore_permissions=True)
	except frappe.ValidationError as err:
		return APIResponse.failed(message=str(err), status_code=400)

	file_doc = save_file(
		simulator_file_name,
		upload_bytes,
		doc.doctype,
		doc.name,
		is_private=0,
		df="simulator_file",
	)
	doc.reload()
	doc.simulator_file = file_doc.file_url
	try:
		doc.save(ignore_permissions=True)
	except frappe.ValidationError as err:
		return APIResponse.failed(message=str(err), status_code=400)

	return APIResponse.success(
		data=_mc_plugin_response_data(doc, simulator_file_name, skipped=False),
		message="MC Plugin created successfully.",
	)


def _mc_plugin_response_data(doc, simulator_file_name, skipped=False):
	return {
		"name": doc.name,
		"service_provider": doc.service_provider,
		"extension_code": doc.extension_code,
		"title": doc.title,
		"library_name": doc.library_name,
		"simulator_file_name": simulator_file_name,
		"simulator_file": doc.simulator_file,
		"manifest_yaml": doc.manifest_yaml,
		"artifact_uri": doc.artifact_uri,
		"artifact_sha256": doc.artifact_sha256,
		"sandbox_policy": frappe.parse_json(doc.sandbox_policy_json or "{}"),
		"major": doc.major,
		"minor": doc.minor,
		"config": frappe.parse_json(doc.config or "{}"),
		"description": doc.description or "",
		"skipped": skipped,
	}
