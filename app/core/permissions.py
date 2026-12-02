from collections.abc import Callable
from enum import Enum

from fastapi import Depends, HTTPException, status

from app.core.dependencies import get_current_user
from app.models import User, UserRole


class Permission(str, Enum):
    MANAGE_USERS = "manage_users"
    MANAGE_SYSTEM_SETTINGS = "manage_system_settings"
    MANAGE_CUSTOMERS = "manage_customers"
    MANAGE_PRODUCTS = "manage_products"
    MANAGE_RAW_MATERIALS = "manage_raw_materials"
    MANAGE_SUPPLIERS = "manage_suppliers"
    MANAGE_PURCHASES = "manage_purchases"
    VIEW_CUSTOMERS = "view_customers"
    VIEW_PRODUCTS = "view_products"
    VIEW_RAW_MATERIALS = "view_raw_materials"
    VIEW_SUPPLIERS = "view_suppliers"
    VIEW_STOCK = "view_stock"
    VIEW_ASSIGNED_CUSTOMERS = "view_assigned_customers"
    CREATE_SALES_ORDERS = "create_sales_orders"
    VIEW_OWN_ORDERS = "view_own_orders"
    VIEW_OWN_SALES_HISTORY = "view_own_sales_history"
    APPROVE_ORDERS = "approve_orders"
    VIEW_PRODUCTION = "view_production"
    MANAGE_BOMS = "manage_boms"
    MANAGE_PRODUCTION_RUNS = "manage_production_runs"
    RECORD_MATERIAL_CONSUMPTION = "record_material_consumption"
    RECORD_FINISHED_GOODS = "record_finished_goods"
    VIEW_SALES = "view_sales"
    VIEW_INVOICES = "view_invoices"
    VIEW_PURCHASES = "view_purchases"
    VIEW_PAYMENTS = "view_payments"
    VIEW_GST_REPORTS = "view_gst_reports"
    EXPORT_AUDIT_REPORTS = "export_audit_reports"
    VIEW_BUSINESS_DASHBOARD = "view_business_dashboard"
    VIEW_STOCK_SUMMARIES = "view_stock_summaries"
    VIEW_PRODUCTION_SUMMARIES = "view_production_summaries"
    VIEW_FINANCIAL_SUMMARIES = "view_financial_summaries"
    VIEW_ALERTS = "view_alerts"
    VIEW_AUDIT_REPORTS = "view_audit_reports"


ROLE_PERMISSIONS: dict[UserRole, frozenset[Permission]] = {
    UserRole.ADMIN: frozenset(Permission),
    UserRole.SALESMAN: frozenset(
        {
            Permission.VIEW_ASSIGNED_CUSTOMERS,
            Permission.VIEW_CUSTOMERS,
            Permission.VIEW_PRODUCTS,
            Permission.CREATE_SALES_ORDERS,
            Permission.VIEW_OWN_ORDERS,
            Permission.VIEW_OWN_SALES_HISTORY,
        }
    ),
    UserRole.PRODUCTION_SUPERVISOR: frozenset(
        {
            Permission.VIEW_PRODUCTION,
            Permission.MANAGE_BOMS,
            Permission.MANAGE_PRODUCTION_RUNS,
            Permission.RECORD_MATERIAL_CONSUMPTION,
            Permission.RECORD_FINISHED_GOODS,
            Permission.VIEW_PRODUCTS,
            Permission.VIEW_RAW_MATERIALS,
            Permission.VIEW_STOCK,
        }
    ),
    UserRole.ACCOUNTANT: frozenset(
        {
            Permission.VIEW_SALES,
            Permission.VIEW_INVOICES,
            Permission.VIEW_PURCHASES,
            Permission.VIEW_PAYMENTS,
            Permission.VIEW_GST_REPORTS,
            Permission.EXPORT_AUDIT_REPORTS,
            Permission.VIEW_CUSTOMERS,
            Permission.VIEW_PRODUCTS,
            Permission.VIEW_RAW_MATERIALS,
            Permission.VIEW_SUPPLIERS,
            Permission.VIEW_STOCK,
            Permission.VIEW_PRODUCTION,
        }
    ),
    UserRole.OWNER: frozenset(
        {
            Permission.VIEW_BUSINESS_DASHBOARD,
            Permission.VIEW_SALES,
            Permission.VIEW_STOCK_SUMMARIES,
            Permission.VIEW_PRODUCTION_SUMMARIES,
            Permission.VIEW_FINANCIAL_SUMMARIES,
            Permission.VIEW_ALERTS,
            Permission.VIEW_AUDIT_REPORTS,
            Permission.VIEW_PURCHASES,
            Permission.VIEW_CUSTOMERS,
            Permission.VIEW_PRODUCTS,
            Permission.VIEW_RAW_MATERIALS,
            Permission.VIEW_SUPPLIERS,
            Permission.VIEW_STOCK,
            Permission.VIEW_PRODUCTION,
        }
    ),
}


def user_has_permission(role: str, permission: Permission) -> bool:
    try:
        parsed_role = UserRole(role)
    except ValueError:
        return False
    return permission in ROLE_PERMISSIONS[parsed_role]


def require_permissions(
    *required_permissions: Permission,
) -> Callable[..., User]:
    def permission_dependency(
        current_user: User = Depends(get_current_user),
    ) -> User:
        if not all(
            user_has_permission(current_user.role, permission)
            for permission in required_permissions
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return permission_dependency
