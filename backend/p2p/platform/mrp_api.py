"""MRP: run the plan through the bills of materials, show the explosion, release the buy lines to the store check."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/mrp", tags=["mrp"])
