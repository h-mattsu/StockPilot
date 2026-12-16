"""How a stock is named in reports: its name with the 4-digit code, so the user can find it in the broker's app."""


def label(name, code, extra=""):
    """``名前（1234）``, or ``名前（1234、extra）``; a name that already carries the code is not repeated."""
    short = str(code)[:4]
    if not name:
        return f"{short}（{extra}）" if extra else short
    if short in name:
        return f"{name}（{extra}）" if extra else name
    return f"{name}（{short}、{extra}）" if extra else f"{name}（{short}）"
