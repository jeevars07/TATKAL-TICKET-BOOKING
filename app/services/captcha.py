"""Simulated CAPTCHA for the practice simulator.

It draws a random 5-character code as a slightly noisy picture. It is meant to be
read by a human (the Phase 6 bot stops here and waits for you). It is not a real
security product.
"""
import random
import secrets

# No 0/O, 1/I/L, so a person never has to guess between look-alike characters.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LENGTH = 5

_COLORS = ("#0b2545", "#13579b", "#1e8e4e", "#9a6200", "#7b1fa2")
_rng = random.SystemRandom()


def new_code():
    return "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))


def render_svg(code):
    """Return an inline <svg> picture of the code (it contains only safe characters)."""
    width, height = 200, 64
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}">',
        f'<rect width="{width}" height="{height}" rx="8" fill="#eef3fa"/>',
    ]
    for index, char in enumerate(code):
        x = 24 + index * 32
        y = 42 + _rng.randint(-5, 5)
        angle = _rng.randint(-22, 22)
        color = _rng.choice(_COLORS)
        parts.append(
            f'<text x="{x}" y="{y}" font-size="32" font-weight="700" '
            f'font-family="Consolas, monospace" fill="{color}" text-anchor="middle" '
            f'transform="rotate({angle} {x} {y})">{char}</text>'
        )
    for _ in range(5):
        x1, x2 = _rng.randint(0, width), _rng.randint(0, width)
        y1, y2 = _rng.randint(0, height), _rng.randint(0, height)
        parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{_rng.choice(_COLORS)}" stroke-width="1.2" opacity="0.55"/>'
        )
    parts.append("</svg>")
    return "".join(parts)