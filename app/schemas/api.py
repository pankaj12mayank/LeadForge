from __future__ import annotations

from pydantic import BaseModel, Field


class SearchCreateRequest(BaseModel):
    query: str = ""
    role: str = ""
    location: str = ""
    industry: str = ""
    company_size: str = ""
    target_count: int = Field(default=10, ge=1, le=500)
    is_saved: bool = False
    schedule_cron: str | None = None


class SearchCreatedResponse(BaseModel):
    search_id: int
    job_id: int
    org_id: int
    status: str
    target_count: int
    query: str


class LeadItem(BaseModel):
    id: int
    name: str | None = None
    company: str | None = None
    email: str | None = None
    score: int | None = None
    tier: str | None = None
    status: str | None = None


class LeadListResponse(BaseModel):
    leads: list[LeadItem]


class ErrorResponse(BaseModel):
    detail: str


class ApiKeyCreatedResponse(BaseModel):
    id: int
    name: str
    prefix: str
    key: str


class WebhookEndpointCreatedResponse(BaseModel):
    id: int
    name: str
    url: str
    secret: str
