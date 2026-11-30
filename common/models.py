from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Transaction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: UUID
    operation: Literal["deposit", "withdraw", "transfer"]
    account: str = Field(min_length=1)
    destination: str | None = None
    amount_cents: int = Field(strict=True, ge=-(2**63), le=2**63-1)

    @model_validator(mode="after")
    def check_destination(self):
        if self.operation == "transfer":
            if not self.destination or self.destination == self.account:
                raise ValueError("Indique una cuenta de destino diferente")
        elif self.destination is not None:
            raise ValueError("Solo las transferencias admiten destino")
        return self

    def rejection(self):
        if self.amount_cents <= 0:
            return "INVALID_AMOUNT"
        if self.amount_cents > 1_000_000:
            return "LIMIT_EXCEEDED"
        if self.amount_cents > 500_000:
            return "REJECTED_FRAUD"
        return None
