"""核心组织名称及历史别名。"""
from fastapi import HTTPException


def default_organization_id(organizations) -> str:
    for name in ("无忧茶院", "无忧茶苑"):
        for org in organizations:
            if org.name.strip() == name and getattr(org, "status", "active") != "archived":
                return org.id
    return ""


def payment_organization_id() -> str:
    from app.services import organization_service

    organization_id = default_organization_id(organization_service.list_organizations())
    if organization_id:
        return organization_id
    raise HTTPException(400, "未找到可用的无忧茶院，请联系管理员检查组织配置")
