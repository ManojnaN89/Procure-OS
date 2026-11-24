"""The chain from a plan line to an RFQ: one read-only service the tracker, the strips and the trace links all read."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/trace", tags=["trace"])
