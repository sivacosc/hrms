# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import now, get_datetime, time_diff_in_seconds


@frappe.whitelist()
def get_employee_security_summary(employee):
	"""
	Get comprehensive security and verification summary for an employee
	Returns: credentials, devices, recent check-ins, and anomalies
	"""
	if not employee:
		frappe.throw(_("Employee is required"))

	# Verify employee exists
	if not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee {0} not found").format(employee))

	return {
		"credentials": get_credentials_summary(employee),
		"devices": get_devices_summary(employee),
		"checkins": get_recent_checkins(employee),
		"anomalies": get_security_anomalies(employee)
	}


def get_credentials_summary(employee):
	"""Get WebAuthn credentials summary with status and usage"""
	credentials = frappe.get_all(
		"Employee WebAuthn Credential",
		filters={"employee": employee},
		fields=[
			"name",
			"device_type",
			"enabled",
			"created_at",
			"last_used",
			"usage_count"
		],
		order_by="created_at desc"
	)

	active_count = sum(1 for c in credentials if c.enabled)
	total_count = len(credentials)

	return {
		"active_count": active_count,
		"total_count": total_count,
		"credentials": credentials,
		"last_used": credentials[0].last_used if credentials and credentials[0].last_used else None
	}


def get_devices_summary(employee):
	"""Get registered devices summary with approval status"""
	devices = frappe.get_all(
		"Employee Device",
		filters={"employee": employee},
		fields=[
			"name",
			"device_name",
			"status",
			"platform",
			"browser",
			"registration_date",
			"last_used",
			"usage_count"
		],
		order_by="registration_date desc"
	)

	status_counts = {
		"Active": 0,
		"Pending": 0,
		"Blocked": 0
	}

	for device in devices:
		status = device.get("status", "Pending")
		if status in status_counts:
			status_counts[status] += 1

	return {
		"total_count": len(devices),
		"status_counts": status_counts,
		"devices": devices,
		"pending_count": status_counts["Pending"]
	}


def get_recent_checkins(employee, limit=20):
	"""Get recent check-ins with full verification details"""
	checkins = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee},
		fields=[
			"name",
			"time",
			"log_type",
			"verification_method",
			"biometric_verified",
			"device_verified",
			"webauthn_credential",
			"registered_device",
			"is_onsite",
			"distance_from_branch",
			"branch_location",
			"device_fingerprint",
			"latitude",
			"longitude",
			"checkin_photo",
			"photo_review_status"
		],
		order_by="time desc",
		limit=limit
	)

	# Enrich check-in data with credential and device names
	for checkin in checkins:
		# Get credential device type if available
		if checkin.webauthn_credential:
			credential = frappe.db.get_value(
				"Employee WebAuthn Credential",
				checkin.webauthn_credential,
				"device_type"
			)
			checkin["credential_device"] = credential

		# Get device name if available
		if checkin.registered_device:
			device = frappe.db.get_value(
				"Employee Device",
				checkin.registered_device,
				"device_name"
			)
			checkin["device_name"] = device

		# Calculate security status
		checkin["security_status"] = calculate_security_status(checkin)
		checkin["has_anomaly"] = check_for_anomalies(checkin)

	return checkins


def calculate_security_status(checkin):
	"""
	Calculate overall security verification status based on verification method and evidence

	Returns: "verified", "partial", "failed"

	Status Meanings:
	- "verified": Verification succeeded with full security policy compliance
	- "partial": Verification succeeded but has policy violations (unregistered device or off-site)
	- "failed": No verification performed (GPS Only) or verification evidence missing
	"""
	verification_method = checkin.get("verification_method", "GPS Only")
	biometric_verified = checkin.get("biometric_verified", 0)
	device_verified = checkin.get("device_verified", 0)
	has_photo = bool(checkin.get("checkin_photo"))
	is_onsite = checkin.get("is_onsite", False)

	# Check if any verification was performed
	has_verification = False

	# WebAuthn verification
	if verification_method == "WebAuthn" and biometric_verified:
		has_verification = True

	# Photo Capture verification
	elif verification_method == "Photo Capture" and has_photo:
		has_verification = True

	# No verification performed - return failed
	if not has_verification:
		return "failed"

	# Verification was performed - check for security policy violations
	has_policy_violation = False

	# Check if device is registered
	if not device_verified:
		has_policy_violation = True

	# Check if check-in was on-site
	if not is_onsite:
		has_policy_violation = True

	# Return partial if verification succeeded but has policy violations
	if has_policy_violation:
		return "partial"

	# Full verification with no policy violations
	return "verified"


def check_for_anomalies(checkin):
	"""
	Check for security anomalies in check-in record
	Returns: True if anomaly detected
	"""
	anomalies = []

	# Unregistered device used
	if not checkin.get("device_verified"):
		anomalies.append("unregistered_device")

	# No biometric verification (should have been used)
	if checkin.get("verification_method") == "GPS Only":
		anomalies.append("no_biometric")

	# Off-site check-in
	if not checkin.get("is_onsite") and checkin.get("latitude"):
		anomalies.append("offsite")

	return len(anomalies) > 0


def get_security_anomalies(employee):
	"""
	Get summary of security anomalies for the employee
	"""
	# Get recent check-ins with issues
	recent_checkins = frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": employee,
			"time": [">=", frappe.utils.add_days(now(), -7)]  # Last 7 days
		},
		fields=["name", "time", "device_verified", "biometric_verified", "is_onsite", "verification_method"]
	)

	anomaly_counts = {
		"unregistered_device": 0,
		"no_biometric": 0,
		"offsite": 0
	}

	for checkin in recent_checkins:
		if not checkin.get("device_verified"):
			anomaly_counts["unregistered_device"] += 1

		if checkin.get("verification_method") == "GPS Only":
			anomaly_counts["no_biometric"] += 1

		if not checkin.get("is_onsite"):
			anomaly_counts["offsite"] += 1

	total_anomalies = sum(anomaly_counts.values())

	# Get pending device approvals
	pending_devices = frappe.db.count(
		"Employee Device",
		{"employee": employee, "status": "Pending"}
	)

	return {
		"total_count": total_anomalies,
		"pending_devices": pending_devices,
		"anomaly_counts": anomaly_counts,
		"has_issues": total_anomalies > 0 or pending_devices > 0
	}


@frappe.whitelist()
def approve_device(device_name):
	"""Quick approve a pending device"""
	device = frappe.get_doc("Employee Device", device_name)
	device.status = "Active"
	device.approved_by = frappe.session.user
	device.approved_on = now()
	device.save(ignore_permissions=True)
	frappe.db.commit()

	return {"success": True, "message": _("Device approved successfully")}


@frappe.whitelist()
def block_device(device_name):
	"""Block a device"""
	device = frappe.get_doc("Employee Device", device_name)
	device.status = "Blocked"
	device.save(ignore_permissions=True)
	frappe.db.commit()

	return {"success": True, "message": _("Device blocked successfully")}
