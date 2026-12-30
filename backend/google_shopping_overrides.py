"""Reviewed Google Shopping-only catalog corrections for the four priority styles.

Keep this deliberately separate from shared material inference: the same builder
serves Meta, Pinterest, GLAMI, TikTok and other integrations. Scope to the
reviewed Shopify variant IDs and verify the current description still contains
its reviewed weight and fibre composition, so a supplier change falls back to
live Shopify data instead of publishing stale overrides.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List

# Product group => (weight, reviewed variant IDs)
_PRODUCTS = {
    "16079822848331": (340, frozenset("58828239995211 58828240027979 58828240060747 58828240093515 58828240126283 58828240159051 58828240191819 58828240224587 58828240257355 58828240290123".split())),
    "16069461147979": (330, frozenset("58776499093835 58776499126603 58776499159371 58776499192139 58776499224907 58776499257675 58776499290443 58776499323211 58776499355979 58776499388747".split())),
    "15957880635723": (200, frozenset("58277695717707 58277695750475 58277695783243 58277695816011 58277695848779 58277695881547 58277695914315 58277695947083 58277695979851 58277696012619".split())),
    "16055034708299": (500, frozenset("58716282159435 58716282192203 58716282224971 58716282257739 58716282290507 58716282323275 58716282356043".split())),
}
_BLEND_GROUPS = {"16079822848331", "16055034708299"}
# Google accepts one main material and up to two secondary materials separated by '/'.
_BLEND_MATERIAL = {
    "en": "80% Cotton/20% Recycled Polyester",
    "es": "80 % algodón/20 % poliéster reciclado",
    "ro": "80% bumbac/20% poliester reciclat",
}
_BLEND_SOURCE = {
    "en": r"80\s*%\s+(?:combed ring-spun )?cotton\s*[,;]\s*20\s*%\s+recycled polyester\b",
    "es": r"80\s*%\s+algodon(?: peinado hilado en anillos)?\s*[,;]\s*20\s*%\s+poliester reciclado\b",
    "ro": r"80\s*%\s+bumbac(?: pieptanat, filat cu inele)?\s*[,;]\s*20\s*%\s+poliester reciclat\b",
}
_MAGENTA_SOURCE = r"90\s*%\s+algodon\s*[,;]\s*10\s*%\s+elastano\b"
_TEE_SOURCE = r"100\s*%\s+algodon peinado hilado en anillos\b"


def _normalize(value: Any) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(value or "").lower()) if not unicodedata.combining(c))


def _spanish_description(group: str, color: str) -> str | None:
    if group == "16079822848331" and color in {"black", "white"}:
        return ("Sudadera con capucha oversize de 340 g/m², 80 % algodón y 20 % poliéster reciclado. "
                "Capucha sin cordones, bolsillo canguro y logotipo de liebre en el pecho y puño. "
                f"Color: {'negro' if color == 'black' else 'blanco'}.")
    if group == "16069461147979" and color == "black/pink":
        return ("Sudadera negra con estampado de humo magenta, 330 g/m², 90 % algodón y 10 % elastano. "
                "Corte holgado, hombros caídos, capucha doble y bolsillo delantero.")
    if group == "15957880635723" and color in {"french navy", "black"}:
        return ("Camiseta oversize de 200 g/m² en 100 % algodón peinado hilado en anillos. "
                "Hombros caídos, cuello ancho acanalado y logotipo de liebre. "
                f"Color: {'azul marino' if color == 'french navy' else 'negro'}.")
    if group == "16055034708299" and color == "black":
        return ("Sudadera negra de cuello redondo en felpa perchada de 500 g/m², 80 % algodón peinado "
                "y 20 % poliéster reciclado. Estampado de liebres en degradado y acabados en canalé de algodón.")
    return None


def apply_google_shopping_overrides(items: List[Dict[str, Any]], *, market: str, locale: str) -> List[Dict[str, Any]]:
    """Change only the approved Google EN/ES/RO product fields, never input data."""
    if (market, locale) not in {("EU", "en"), ("ES", "es"), ("RO", "ro")}:
        return items
    result = []
    for item in items:
        group = str(item.get("item_group_id") or "")
        spec = _PRODUCTS.get(group)
        if spec is None or str(item.get("id") or "") not in spec[1]:
            result.append(item)
            continue
        desc = _normalize(item.get("description"))
        if not re.search(rf"\b{spec[0]}\s*g/m2\b", desc):
            result.append(item)
            continue
        if group in _BLEND_GROUPS:
            source_matches = bool(re.search(_BLEND_SOURCE[locale], desc))
        elif locale == "es":
            pattern = _MAGENTA_SOURCE if group == "16069461147979" else _TEE_SOURCE
            source_matches = bool(re.search(pattern, desc))
        else:
            source_matches = False
        if not source_matches:
            result.append(item)
            continue
        updates = {}
        if group in _BLEND_GROUPS and str(item.get("material") or "").casefold() == "recycled polyester":
            updates["material"] = _BLEND_MATERIAL[locale]
        if locale == "es":
            optimized = _spanish_description(group, str(item.get("color") or "").strip().casefold())
            if optimized:
                updates["description"] = optimized
        result.append({**item, **updates} if updates else item)
    return result
