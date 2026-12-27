"""The sentences that the skill-listing report shows to a person.

``jacked.skill_listing`` measures the listing and picks the settings; this
module only words the result. It takes numbers and report dicts, and imports
nothing from ``jacked.skill_listing``.
"""
from __future__ import annotations


def _format_tokens(n: int) -> str:
    if n >= 10_000:
        return f"{round(n / 1000)}k"
    if n >= 1000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return str(n)


def _format_chars(n: int) -> str:
    return _format_tokens(n)


def _format_percent(fraction: float) -> str:
    return f"{round(fraction * 100, 2):g}%"


def window_label(window: int) -> str:
    if window == 1_000_000:
        return "1M-token"
    if window % 1000 == 0 and window < 1_000_000:
        return f"{window // 1000}k-token"
    return f"{window:,}-token"


def recommendation_text(
    max_desc: int, fraction: float, extra_tokens: int, env_var: str | None = None,
    fits: bool = True, *, unused_bare: int = 0, same_budget: bool = False,
) -> str:
    """What the apply step writes, and what the user gets for it.

    ``env_var`` names the variable that sets the budget, if one does.
    ``unused_bare`` is how many never-used skills stay as bare names when every
    used one shows its description; it is 0 when that is not the result.

    >>> recommendation_text(250, 0.01, 0, fits=False, unused_bare=118, same_budget=True)
    'Cap descriptions at 250 characters and keep the 1% budget. Every skill you have used \
then shows its description, cut to that length if it is longer. 118 you have not used show \
as names only: turn off the skills, packs or plugins you do not use.'
    >>> recommendation_text(250, 0.02, 6300)
    'Cap descriptions at 250 characters and use a 2% budget (about 6.3k more tokens per session).'
    """
    if env_var:
        text = (f"Cap descriptions at {max_desc} characters. The budget comes from "
                f"{env_var}, so jacked cannot raise it")
    else:
        verb = "keep the" if same_budget else "use a"
        text = (f"Cap descriptions at {max_desc} characters and {verb} "
                f"{_format_percent(fraction)} budget")
    if extra_tokens > 0:
        text += f" (about {_format_tokens(extra_tokens)} more tokens per session)"
    text += "."
    if unused_bare:
        text += (" Every skill you have used then shows its description, cut to that "
                 "length if it is longer. "
                 f"{_names_only(unused_bare)}: turn off the skills, packs or plugins "
                 "you do not use.")
    elif not fits:
        text += " Some skills still show without a description. Turn off skills you do not use."
    return text


def _names_only(count: int) -> str:
    show = "shows as a name only" if count == 1 else "show as names only"
    return f"{count} you have not used {show}"


def applied_text(max_desc: int, fraction: float, dropped_after: int,
                 window: int | None = None, overridden_by: list[str] | None = None,
                 *, used_shown: bool = False) -> str:
    """Confirmation after a write, in the same plain style, naming the window.

    ``used_shown``: the skills still without a description are all never-used
    ones, which is what the recommendation promised, so it reads as done.

    >>> applied_text(450, 0.01, 116, 1_000_000, used_shown=True)
    'Saved. Descriptions are capped at 450 characters and the budget is 1%. Every skill \
you have used shows its description with a 1M-token context window. 116 you have not used \
show as names only. New Claude Code sessions use the change.'

    When another settings file also sets a listing value, it wins over the
    user settings, so the message says the saved values are NOT in effect.
    """
    if overridden_by:
        return (f"Saved to your user settings: descriptions capped at {max_desc} characters "
                f"and a {_format_percent(fraction)} budget. These saved values are overridden "
                f"by {', '.join(overridden_by)}, which also sets them, so Claude Code does not "
                "use them. Change that file to change the listing.")
    where = f" with a {window_label(window)} context window" if window else ""
    text = (f"Saved. Descriptions are capped at {max_desc} characters and the budget is "
            f"{_format_percent(fraction)}.")
    if dropped_after and used_shown:
        text += (f" Every skill you have used shows its description{where}. "
                 f"{_names_only(dropped_after)}.")
    elif dropped_after:
        noun = "skill shows" if dropped_after == 1 else "skills show"
        text += f" {dropped_after} {noun} without a description{where}."
    else:
        text += f" Every skill shows its description{where}."
    return text + " New Claude Code sessions use the change."


def nothing_to_apply_text(reason: str, window: int) -> str:
    """Why Apply wrote nothing. ``reason`` is the report's ``recommendation_reason``.

    >>> nothing_to_apply_text("all_shown", 200_000)
    'Every skill already shows its description with a 200k-token context window. \
Nothing changed.'
    >>> nothing_to_apply_text("used_shown", 1_000_000)
    'Every skill you have used already shows its description with a 1M-token context \
window. Only skills you have not used show as names. Nothing changed.'
    >>> nothing_to_apply_text("nothing_helps", 1_000_000)
    'No setting that jacked recommends shows more descriptions with a 1M-token context \
window. Turn off skills, packs or plugins you do not use. Nothing changed.'
    """
    where = f" with a {window_label(window)} context window"
    if reason == "all_shown":
        why = f"Every skill already shows its description{where}."
    elif reason == "used_shown":
        why = (f"Every skill you have used already shows its description{where}. "
               "Only skills you have not used show as names.")
    else:
        why = (f"No setting that jacked recommends shows more descriptions{where}. "
               "Turn off skills, packs or plugins you do not use.")
    return why + " Nothing changed."


def summary_short(report: dict) -> str:
    """One status line that always names the window it is about."""
    label = window_label(report["context_window"])
    size = f"({_format_chars(report['full_chars'])} of {_format_chars(report['budget_chars'])} characters)"
    n = report["dropped_count"]
    reason = report.get("recommendation_reason")
    if n == 0:
        text = f"With a {label} context window, every skill shows its description {size}."
    elif reason == "used_shown":
        # The goal state: say it as done, not as a fault to fix.
        text = (f"With a {label} context window, every skill you have used shows its "
                f"description. {_names_only(n)} {size}.")
    else:
        noun = "skill shows" if n == 1 else "skills show"
        text = (f"With a {label} context window, {n} {noun} without a description, "
                f"so Claude rarely picks them {size}.")
    for key, other in sorted(report["windows"].items(), key=lambda kv: int(kv[0])):
        if int(key) == report["context_window"] or not other["dropped_count"]:
            continue
        m = other["dropped_count"]
        noun = "skill shows" if m == 1 else "skills show"
        text += f" With a {window_label(int(key))} window, {m} {noun} without a description."
    if reason == "nothing_helps":
        text += (" No setting that jacked recommends shows more: turn off skills, packs "
                 "or plugins you do not use.")
    if not report.get("window_known", True):
        text = (f"Your model's context window is unknown, so this uses a {label} window. "
                + text)
    return text


def summary_text(report: dict) -> str:
    """The CLI status line."""
    return "Skill listing: " + summary_short(report)
