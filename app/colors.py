"""Built-in color names for the color search on the filament form.

Hex values are approximations to get you close; tweak with the picker if needed.
"""
import re

COLORS = [
    # whites / greys / blacks
    ("White", "FFFFFF"), ("Snow White", "FFFAFA"), ("Ivory", "FFFFF0"), ("Bone White", "E3DAC9"),
    ("Ceramic White", "F2F0EB"), ("Jade White", "F0F4EE"), ("Cream", "FFFDD0"),
    ("Off White", "F5F5F0"), ("Beige", "E8D9C0"), ("Light Grey", "D3D3D3"),
    ("Silver", "C0C0C0"), ("Grey", "808080"), ("Ash Grey", "B2BEB5"), ("Slate Grey", "708090"),
    ("Dark Grey", "4A4A4A"), ("Charcoal", "36454F"), ("Space Grey", "5E5E63"),
    ("Black", "000000"), ("Midnight Black", "101114"), ("Jet Black", "0A0A0A"),
    ("Galaxy Black", "1B1B24"),
    # reds / pinks
    ("Red", "D42A2A"), ("Bright Red", "FF1A1A"), ("Cherry Red", "D2042D"), ("Scarlet", "FF2400"),
    ("Crimson", "DC143C"), ("Fire Engine Red", "CE2029"), ("Wine Red", "722F37"),
    ("Burgundy", "800020"), ("Maroon", "800000"), ("Rose", "FF007F"), ("Rose Gold", "B76E79"),
    ("Pink", "FFC0CB"), ("Hot Pink", "FF69B4"), ("Sakura Pink", "F7C6D3"), ("Baby Pink", "F4C2C2"),
    ("Salmon", "FA8072"), ("Coral", "FF7F50"), ("Magenta", "D6247E"), ("Fuchsia", "FF00FF"),
    # oranges / browns
    ("Orange", "FF7A00"), ("Bright Orange", "FF8C1A"), ("Burnt Orange", "CC5500"),
    ("Pumpkin Orange", "FF7518"), ("Peach", "FFCBA4"), ("Apricot", "FBCEB1"),
    ("Terracotta", "E2725B"), ("Rust", "B7410E"), ("Copper", "B87333"), ("Bronze", "CD7F32"),
    ("Brown", "7B4A2D"), ("Chocolate", "5C3317"), ("Coffee Brown", "4B3621"),
    ("Roasted Chestnut", "5A2E1E"), ("Walnut", "773F1A"), ("Wood", "A0785A"), ("Tan", "D2B48C"),
    ("Sand", "C2B280"), ("Khaki", "C3B091"), ("Caramel", "C68E17"),
    # yellows / golds
    ("Yellow", "FFE100"), ("Bright Yellow", "FFEF00"), ("Lemon Yellow", "FFF44F"),
    ("Sunflower Yellow", "FFC512"), ("Mustard", "E1AD01"), ("Butter Yellow", "FFFD74"),
    ("Gold", "D4AF37"), ("Light Gold", "E6C55A"), ("Champagne", "F7E7CE"),
    # greens
    ("Green", "1FA34A"), ("Grass Green", "4CAF50"), ("Bright Green", "66FF00"),
    ("Lime Green", "32CD32"), ("Neon Green", "39FF14"), ("Mint Green", "98FF98"),
    ("Sage Green", "9CAF88"), ("Olive Green", "6B7F3A"), ("Army Green", "4B5320"),
    ("Forest Green", "228B22"), ("Dark Green", "1B4D2E"), ("Emerald", "50C878"),
    ("Jade", "00A86B"), ("Pine Green", "01796F"), ("Apple Green", "8DB600"),
    # blues / teals
    ("Blue", "1E5BD8"), ("Bright Blue", "0096FF"), ("Royal Blue", "4169E1"),
    ("Cobalt Blue", "0047AB"), ("Navy Blue", "1B2A57"), ("Midnight Blue", "191970"),
    ("Marine Blue", "042E60"), ("Sky Blue", "87CEEB"), ("Baby Blue", "A1CAF1"),
    ("Light Blue", "ADD8E6"), ("Powder Blue", "B0E0E6"), ("Ice Blue", "D6ECEF"),
    ("Blue Grey", "6699CC"), ("Steel Blue", "4682B4"), ("Denim", "1560BD"),
    ("Cyan", "00B7EB"), ("Turquoise", "40E0D0"), ("Aqua", "00FFFF"), ("Teal", "008080"),
    ("Petrol", "005F6A"),
    # purples
    ("Purple", "6A3FB5"), ("Violet", "8F00FF"), ("Lavender", "B57EDC"),
    ("Lavender Purple", "967BB6"), ("Lilac", "C8A2C8"), ("Plum", "8E4585"),
    ("Grape", "6F2DA8"), ("Indigo", "4B0082"), ("Mauve", "E0B0FF"),
    # pastels
    ("Pastel Pink", "FFD1DC"), ("Pastel Blue", "AEC6CF"), ("Pastel Green", "B2E2B2"),
    ("Pastel Yellow", "FDFD96"), ("Pastel Purple", "C3B1E1"), ("Pastel Orange", "FFB347"),
    ("Pastel Mint", "C1F0DB"),
    # neon / special
    ("Neon Pink", "FF44CC"), ("Neon Orange", "FF5F1F"), ("Neon Yellow", "DFFF11"),
    ("Glow Green", "B8F5A0"), ("Glow Blue", "A0E8F5"),
    # light / dark shades
    ("Light Red", "FF6B6B"), ("Dark Red", "8B0000"),
    ("Light Orange", "FFB366"), ("Dark Orange", "D35400"),
    ("Light Yellow", "FFF59D"), ("Dark Yellow", "C9A400"),
    ("Light Green", "90EE90"), ("Dark Olive Green", "556B2F"),
    ("Dark Blue", "00308F"), ("Light Teal", "7FD1C7"), ("Dark Teal", "014D4E"),
    ("Light Cyan", "B2EBF2"), ("Dark Cyan", "008B8B"),
    ("Light Purple", "CBA6E3"), ("Dark Purple", "3E1A5B"),
    ("Light Pink", "FFB6C1"), ("Dark Pink", "C2185B"),
    ("Light Brown", "B5835A"), ("Dark Brown", "3E2723"),
    ("Medium Grey", "9E9E9E"), ("Light Beige", "F3EAD8"),
    # transparent / clear (marked so the swatch shows as see-through)
    ("Clear", "F4F8FA"), ("Transparent", "F4F8FA"), ("Natural", "EFE9DA"),
    ("Transparent Red", "D42A2A"), ("Transparent Orange", "FF7A00"),
    ("Transparent Yellow", "FFE100"), ("Transparent Green", "1FA34A"),
    ("Transparent Blue", "1E5BD8"), ("Transparent Teal", "008080"),
    ("Transparent Purple", "6A3FB5"), ("Transparent Pink", "FF69B4"),
    ("Transparent Grey", "808080"), ("Transparent Black", "222222"),
]

TRANSPARENT_WORDS = ("transparent", "clear", "translucent", "trans ")


def looks_transparent(name: str) -> bool:
    n = f"{(name or '').lower()} "
    return any(w in n for w in TRANSPARENT_WORDS)


MULTI_PREFIX = re.compile(r"^\s*(dc|tc|dual[\s-]*colou?r|tri[\s-]*colou?r|dual|tri)\s*[-:]?\s*", re.I)


def parse_multicolor(name: str):
    """'DC-Black & Blue' -> ['000000', '1E5BD8'];  'TC-Orange-Blue-Green' -> 3 hexes.
    Returns None unless the name is a dual/tri name and every part is a known color."""
    m = MULTI_PREFIX.match(name or "")
    if not m:
        return None
    parts = [p.strip() for p in re.split(r"\s*(?:&|/|,|\+|-|\band\b)\s*", name[m.end():]) if p.strip()]
    lookup = {n.lower(): h for n, h in COLORS}
    if not 2 <= len(parts) <= 3 or any(p.lower() not in lookup for p in parts):
        return None
    return [lookup[p.lower()] for p in parts]
