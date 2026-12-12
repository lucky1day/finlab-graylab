"""Readable presentation for periodic mining results and curated factors."""
from functools import lru_cache
from pathlib import Path

from dashboard.build_dashboard import (
    FACTOR_CONSTRUCTION_NAMES,
    _factor_field_names,
    _formula_profile,
    display_factor_formula,
)


@lru_cache(maxsize=8)
def _labels(root: str, signatures: tuple) -> dict[str, str]:
    return _factor_field_names(Path(root))


def periodic_factor_presentation(root: Path, frequency: str, tenor: str,
                                 method: str, formula: str, rank: int | None = None) -> dict:
    """Keep immutable source IDs separate from human labels and readable codes."""
    prefix, title = {
        'daily': ('DAILY', '日频'),
        'weekly': ('WEEK', '周收'),
        'monthly': ('MONTH', '月中收'),
    }[frequency]
    root = Path(root).resolve()
    sources = (root / 'data' / 'indicator_dictionary.csv',
               root / 'data' / 'indicator_dictionary_supplement.csv',
               root / 'config' / 'project.json')
    signatures = tuple((path.stat().st_mtime_ns, path.stat().st_size)
                       if path.exists() else None for path in sources)
    known = dict(_labels(str(root), signatures))
    operator, fields, _ = _formula_profile(formula, known)
    unresolved = fields.difference(known)
    for field in fields:
        known.setdefault(field, '待释义指标')
    ordered = sorted(fields, key=lambda field: (formula.find(field), field))
    inputs = '、'.join(known[field] for field in ordered[:2]) if ordered else '待释义输入'
    if len(ordered) > 2:
        inputs += f'等{len(ordered)}项'
    construction = FACTOR_CONSTRUCTION_NAMES.get(operator, '组合')
    code = f'{prefix}-{tenor.upper()}-{method.upper()}-{rank:03d}' if rank is not None else None
    return {'factor_name': f'{title}{tenor.upper()}｜{inputs}｜{construction}',
            'formula_display': display_factor_formula(formula, known),
            'name_resolution_complete': not unresolved,
            **({'factor_code': code} if code else {})}
