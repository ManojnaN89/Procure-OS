"""The ERP connection: what we pull from, what a sync touched and why a row was refused. Filled in by the ERP stream."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/erp", tags=["erp"])
