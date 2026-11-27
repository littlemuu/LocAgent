"""Reserve at the frozen worst-case rate and settle from provider usage."""

from datetime import datetime
from decimal import Decimal
import time
from zoneinfo import ZoneInfo

from bindings import CONFIG
from locagent_e2e.ledger import BudgetStop, Ledger


NANO = 10**9
REQUEST_CONTEXT = 1_048_576
PRICES = CONFIG["prices_cny_per_million"]
HIT, MISS, OUTPUT = (int(Decimal(str(PRICES[key])) * 1000)
                     for key in ("cache_hit_peak", "cache_miss_peak", "output_peak"))
OFFPEAK = Decimal(str(PRICES["offpeak_multiplier"]))
SHANGHAI = ZoneInfo("Asia/Shanghai")


def confirmed_cost(state):
    return sum(call.get("settled_nanocny", 0) for call in state["calls"])


def peak_at(timestamp):
    local = datetime.fromtimestamp(timestamp, SHANGHAI)
    return local.weekday() < 5 and (9 <= local.hour < 12 or 14 <= local.hour < 18)


class Phase6Ledger(Ledger):
    def __init__(self, path, limit_cny, *, smoke=False, bound_by_request_bytes=False):
        super().__init__(path, limit_cny)
        self.smoke = smoke
        self.bound_by_request_bytes = bound_by_request_bytes

    def reserve(self, request_bytes, max_tokens, context):
        input_bound = min(REQUEST_CONTEXT, request_bytes + 4096) if self.bound_by_request_bytes else REQUEST_CONTEXT
        reservation = input_bound * MISS + max_tokens * OUTPUT

        def action(state):
            if state["stopped"]:
                return state["stopped"]
            if any(c["status"] == "reserved" for c in state["calls"]):
                state["stopped"] = "unconfirmed_request"
                return state["stopped"]
            if confirmed_cost(state) + reservation > state["limit_microcny"] * 1000:
                state["stopped"] = "shared_cny_limit"
                return state["stopped"]
            call = {
                "sequence": len(state["calls"]) + 1,
                "status": "reserved",
                "context": context,
                "started_at": time.time(),
                "input_token_bound": request_bytes + 4096,
                "max_output_tokens": max_tokens,
                "reserved_nanocny": reservation,
            }
            state["calls"].append(call)
            return call.copy()

        result = self.update(action)
        if isinstance(result, str):
            raise BudgetStop(result)
        return result

    def settle(self, sequence, raw, elapsed):
        def action(state):
            call = state["calls"][sequence - 1]
            if call["status"] != "reserved":
                raise ValueError("request_already_settled")
            usage = raw["usage"]
            prompt, completion, total, hit, miss = (
                usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                                       "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"))
            if (any(type(v) is not int or v < 0 for v in (prompt, completion, total, hit, miss)) or
                    prompt + completion != total or hit + miss != prompt or
                    prompt > min(call["input_token_bound"], REQUEST_CONTEXT) or completion > call["max_output_tokens"]):
                raise ValueError("invalid_provider_usage")
            model = raw.get("model")
            if not isinstance(model, str) or not model:
                raise ValueError("missing_actual_model")
            peak = peak_at(call["started_at"])
            tariff = Decimal(1) if peak else OFFPEAK
            settled = int((hit * HIT + miss * MISS + completion * OUTPUT) * tariff)
            call.update(
                status="received", usage=usage, actual_model=model,
                response_id=raw.get("id"), system_fingerprint=raw.get("system_fingerprint"),
                elapsed_seconds=elapsed, peak=peak, settled_nanocny=settled,
                all_miss_peak_nanocny=prompt * MISS + completion * OUTPUT,
                released_nanocny=call["reserved_nanocny"] - settled,
            )
            if len({c["actual_model"] for c in state["calls"] if c["status"] == "received"}) > 1:
                state["stopped"] = "actual_model_identifier_drift"
            elif self.smoke and confirmed_cost(state) > 2 * NANO:
                state["stopped"] = "smoke_settlement_above_2_cny"
            return call.copy()

        return self.update(action)

    def stop(self, reason):
        def action(state):
            if not state["stopped"]:
                state["stopped"] = reason

        return self.update(action)
