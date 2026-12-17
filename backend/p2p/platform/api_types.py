"""Bounded numbers for request bodies: a value too long for its column is a 422, never a database overflow.

Each type has no more whole digits than the narrowest column it is stored in (see the migrations), so a value that
passes fits its column."""

from decimal import Decimal
from typing import Annotated

from pydantic import Field

# Rupees to the paisa, up to 999,999,999,999.99: fits numeric(14,2) and every wider money column.
Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2)]
# A percentage up to 999.9999: fits numeric(9,4); the numeric(5,2) ones (touchless price tolerance, split saving) are
# refused above 100 by their service before they are stored, and extra places round there as before.
Percent = Annotated[Decimal, Field(max_digits=7, decimal_places=4)]
# A supplier selection weight: numeric(6,2).
Weight = Annotated[Decimal, Field(max_digits=6, decimal_places=2)]
# A quantity: numeric(18,4).
Quantity = Annotated[Decimal, Field(max_digits=18, decimal_places=4)]
# A whole number stored in an integer column.
Count = Annotated[int, Field(ge=-2_147_483_648, le=2_147_483_647)]
# One value of a rule whose fields mix rupees, percentages and whole days (the buying route, price thresholds): no more
# whole digits than an integer column holds.
Threshold = Annotated[Decimal, Field(max_digits=13, decimal_places=4)]
