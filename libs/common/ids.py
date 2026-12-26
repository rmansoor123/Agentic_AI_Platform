"""Prefixed ULIDs, e.g. agt_01J... (spec section 4)."""

from ulid import ULID

PREFIXES = frozenset(
    "agt ver tool trc org req ses run usr mer snp apr pdc gev evr rev cas idn grt key act call aud msg mem ntf ksw inc exp prv int".split()
)


def new_id(prefix: str) -> str:
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix: {prefix}")
    return f"{prefix}_{ULID()}"
