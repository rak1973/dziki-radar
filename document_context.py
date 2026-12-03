"""Źródłowe podstawy przypisania okresów i zakresów w dokumentach."""

import re


REGION = re.compile(r'\b(?:North America|Latin America|Europe|Asia Pacific|'
                    r'emerging markets?|developed markets?|Argentina)\b', re.I)
SEGMENT = re.compile(r'\b(?:reportable segment|segment|business unit|division)\b', re.I)
COMPANY = re.compile(r"\b(?:consolidated|total company|company[ -]wide|enterprise[ -]wide|"
                     r"group[ -]wide|entire company|company.s net revenues?)\b", re.I)


def scope_at(text):
    region, segment, company = REGION.search(text), SEGMENT.search(text), COMPANY.search(text)
    if company and (region or segment):
        return 'unknown'
    if region:
        return 'region'
    if segment:
        return 'segment'
    return 'company' if company else 'unknown'


def cell_geometry(cells):
    """Rozwiń kolumny. Nietypowa geometria pozostaje bez przypisania."""
    expanded = []
    for value, attrs in cells:
        try:
            width = int(attrs.get('colspan', '1'))
        except (ValueError, TypeError):
            return []
        if not 1 <= width <= 64 or attrs.get('rowspan', '1') != '1' or len(expanded) + width > 128:
            return []
        expanded.extend([value] * width)
    return expanded


def table_header(cells):
    return (len(cells) > 1 and not any('%' in value for value in cells) and any(
        re.search(r'\b(?:quarters?|months?|year|TTM|FY|20[0-9]{2})\b', value, re.I) for value in cells[1:]
    ) and not re.search(r'\b(?:organic|revenues?|sales|growth)\b', cells[0], re.I))
