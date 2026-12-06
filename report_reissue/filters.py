"""The two blank-line filters used by the report templates."""


def trim_rows(text):
    """Strip leading/trailing whitespace on every line, keeping the lines."""

    return "\n".join(line.strip() for line in text.split("\n"))


def drop_blank(text):
    """Remove every line that is empty or contains only whitespace."""

    return "\n".join(line for line in text.split("\n") if line.strip())


def mark_checked(text):
    """Mark a rendered row as review-checked."""

    return text.rstrip("\n") + "|ok\n"
