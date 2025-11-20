import frappe
from frappe import _
from frappe.utils import (
    now_datetime,
    get_datetime,
    today,
    add_days,
    get_time,
    getdate,
    time_diff_in_hours,
)
from datetime import datetime, timedelta


@frappe.whitelist(allow_guest=False)
def check_pending_checkout(login_manager=None):
    """
    Check if logged-in employee has pending checkout from previous working day
    Called via on_login hook
    """
    # Get employee linked to current user
    employee = frappe.get_value("Employee", {"user_id": frappe.session.user}, "name")

    if not employee:
        return  # Not an employee user

    # Check for pending checkout from previous working day
    pending = get_pending_checkout(employee)

    if pending:
        # Set session variable to trigger client-side dialog
        frappe.cache().hset("pending_checkout", frappe.session.user, frappe.as_json(pending))


def get_pending_checkout(employee):
    """
    Detect if employee has unclosed checkin from previous working day
    Returns dict with pending checkin details or None
    """
    from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

    # Get previous day
    previous_day = add_days(today(), -1)
    previous_day_date = getdate(previous_day)

    # Check if previous day was a holiday
    holiday_list = frappe.get_value("Employee", employee, "holiday_list")
    if holiday_list and is_holiday(holiday_list, previous_day_date):
        return None  # Skip holidays

    # Get shift assignment for previous day
    shift_details = get_employee_shift_for_date(employee, previous_day_date)

    if not shift_details:
        return None  # No shift assigned

    # Get all checkins from previous day
    shift_start = datetime.combine(previous_day_date, get_time(shift_details.start_time))
    shift_end = datetime.combine(previous_day_date, get_time(shift_details.end_time))

    # Extend search window to include grace periods
    search_start = shift_start - timedelta(
        minutes=shift_details.begin_check_in_before_shift_start_time or 60
    )
    search_end = shift_end + timedelta(
        minutes=shift_details.allow_check_out_after_shift_end_time or 60
    )

    checkins = frappe.get_all(
        "Employee Checkin",
        filters={
            "employee": employee,
            "time": [">=", search_start],
            "time": ["<=", search_end],
            "skip_auto_attendance": 0,
        },
        fields=["name", "time", "log_type", "shift"],
        order_by="time asc",
    )

    if not checkins:
        return None

    # Determine if there's a pending checkout based on shift mode
    shift_mode = shift_details.determine_check_in_and_check_out

    has_pending = False
    last_checkin = checkins[-1]

    if shift_mode == "Strictly based on Log Type in Employee Checkin":
        # Office Day mode - check if last entry is IN
        if last_checkin.log_type == "IN":
            has_pending = True
    else:
        # General Shift mode - check if odd number of checkins
        if len(checkins) % 2 == 1:
            has_pending = True

    if has_pending:
        # Get employee details
        employee_data = frappe.db.get_value(
            "Employee", employee, ["name", "employee_name"], as_dict=True
        )

        # Calculate suggested checkout time (shift end time)
        suggested_checkout = shift_end

        return {
            "checkin_id": last_checkin.name,
            "checkin_time": last_checkin.time.isoformat(),
            "checkin_date": previous_day_date.isoformat(),
            "employee": employee_data.name,
            "employee_name": employee_data.employee_name,
            "shift": last_checkin.shift or shift_details.name,
            "shift_mode": shift_mode,
            "suggested_checkout": suggested_checkout.isoformat(),
            "shift_end": shift_end.isoformat(),
        }

    return None


def get_employee_shift_for_date(employee, date):
    """Get shift assignment and shift type details for a specific date"""
    from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift

    timestamp = datetime.combine(date, get_time("09:00:00"))
    shift_details = get_employee_shift(employee, timestamp, consider_default_shift=True)

    return shift_details.shift_type if shift_details else None


@frappe.whitelist()
def submit_manual_checkout(checkin_id, checkout_time):
    """
    Submit manual checkout entered by employee
    Validates and creates OUT checkin record
    """
    # Get original checkin
    original_checkin = frappe.get_doc("Employee Checkin", checkin_id)

    # Validate checkout time
    checkout_dt = get_datetime(checkout_time)
    checkin_dt = get_datetime(original_checkin.time)

    # Validation 1: Must be after check-in time
    if checkout_dt <= checkin_dt:
        frappe.throw(_("Checkout time must be after check-in time"))

    # Validation 2: Cannot be in the future
    if checkout_dt > now_datetime():
        frappe.throw(_("Checkout time cannot be in the future"))

    # Get shift details
    shift_name = original_checkin.shift
    if not shift_name:
        frappe.throw(_("Shift information not found in original checkin"))

    shift_mode = frappe.db.get_value(
        "Shift Type", shift_name, "determine_check_in_and_check_out"
    )

    # Create manual checkout entry
    checkout_doc = frappe.new_doc("Employee Checkin")
    checkout_doc.employee = original_checkin.employee
    checkout_doc.time = checkout_dt
    checkout_doc.shift = shift_name
    checkout_doc.device_id = "Manual Entry"

    if shift_mode == "Strictly based on Log Type in Employee Checkin":
        checkout_doc.log_type = "OUT"

    # Mark as manual entry in custom field if it exists, otherwise skip
    if hasattr(checkout_doc, "manual_entry"):
        checkout_doc.manual_entry = 1

    # Save without permissions (employee submitting their own)
    checkout_doc.flags.ignore_permissions = True
    checkout_doc.insert()

    # Add comment for audit trail
    frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Employee Checkin",
            "reference_name": checkout_doc.name,
            "content": _(
                "Manual checkout entered by employee {0} on login. Original check-in: {1}"
            ).format(
                frappe.get_value("Employee", original_checkin.employee, "employee_name"),
                frappe.format(checkin_dt, {"fieldtype": "Datetime"}),
            ),
        }
    ).insert(ignore_permissions=True)

    # Also add comment to original checkin
    frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Employee Checkin",
            "reference_name": original_checkin.name,
            "content": _("Manual checkout created: {0}").format(checkout_doc.name),
        }
    ).insert(ignore_permissions=True)

    frappe.db.commit()

    # Clear the pending checkout cache
    frappe.cache().hdel("pending_checkout", frappe.session.user)

    return {
        "success": True,
        "message": _("Checkout time recorded successfully"),
        "checkout_id": checkout_doc.name,
    }


@frappe.whitelist()
def get_pending_checkout_info():
    """
    API to check if current user has pending checkout
    Called from client-side on page load
    """
    pending_data = frappe.cache().hget("pending_checkout", frappe.session.user)

    if pending_data:
        return frappe.parse_json(pending_data)

    return None
