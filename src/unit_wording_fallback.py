"""Exact wording equivalences for a second search when strict unit pricing abstains."""
from functools import lru_cache
import re


# Each expression preserves the specified work. Scope verbs and qualifiers are retained.
EXPANSIONS = tuple((re.compile(pattern), word) for pattern, word in (
    (r"\bpolyvinyl[ -]+chloride\b", "pvc"),
    (r"\bhigh[ -]+density[ -]+polyethylene\b", "hdpe"),
    (r"\bductile[ -]+iron[ -]+pipe\b", "dip"),
    (r"\breinforced[ -]+concrete[ -]+pipe\b", "rcp"),
    (r"\bcorrugated[ -]+metal[ -]+pipe\b", "cmp"),
    (r"\bstandard[ -]+dimension[ -]+ratio\b", "sdr"),
    (r"\bhorizontal[ -]+directional[ -]+drilling\b", "hdd"),
    (r"\bopen[ -]+trench\b", "open cut"),
    (r"\b(?:rock|stone)[ -]+rip[ -]*rap\b", "rock riprap"),
    (r"\bfire[ -]+hyd\b\.?", "fire hydrant"),
    (r"\bas (?:shown|indicated) on (?:the )?plans\b", " "),
    (r'(?<=\d)["″](?!\d)', " inch "),
    (r"(?<=\d)['′](?!\d)", " ft "),
    (r"(?<=\d)[ -]*(?:inches|inch|in\b)\b", " inch "),
    (r"(?<=\d)[ -]*(?:feet|foot|ft)\b", " ft "),
    (r"\bsdr[ -]*(?=\d)", "sdr "),
))


@lru_cache(maxsize=32768)
def wording_key(description):
    text = description.casefold().strip()
    for pattern, expansion in EXPANSIONS:
        text = pattern.sub(expansion, text)
    # Keep decimals, fractions, signs, numeric separators and the order of dimensions.
    return " ".join(text.split()).rstrip(" .")


def physical_key(position):
    spec = position.spec
    return (position.market, position.family, position.unit, spec.material,
            spec.size, spec.size_bucket, wording_key(position.normalized_description),
            wording_key(position.description))
