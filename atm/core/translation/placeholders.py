import re
from typing import List, Tuple, Dict, Optional, NamedTuple


class Placeholder(NamedTuple):
    token: str
    value: str
    kind: str  # "control-code", "format", "template", "tag"


# Master token patterns:
# 1. RPG Maker control codes: \V[n], \C[n], \N[\V[1]], and standalone \n, \r, \t, \G, \{, \}, \., \|, \!, \>, \<, \$, \^, \\
CONTROL_CODE_PATTERN = r"\\(?:[A-Za-z]+\[(?:[^[\]\r\n]|\[[^[\]\r\n]*\])*\]|\\|[nrtGg]|\{|\}|\.|\||!|>|<|\$|\^)"
# 2. Format tokens: %s, %d, %2d, %.2f, %(name)s
FORMAT_TOKEN_PATTERN = r"%(?:\d+|(?:\.\d+)?[sdif])|%\([A-Za-z0-9_]+\)[sdif]"
# 3. Template tokens: {name}, {color=#fff}, {font=...}, {0}, [player], [name]
TEMPLATE_TOKEN_PATTERN = r"\{[^{}\r\n]+\}|\[[^[\]\r\n]+\]"
# 4. XML / HTML / Unity UGUI tags: <color=#fff>, </color>, <b>, </b>, etc.
TAG_PATTERN = r"<\/?[A-Za-z][^<>\n]*>"

COMBINED_PATTERN = re.compile(
    f"({CONTROL_CODE_PATTERN})|({FORMAT_TOKEN_PATTERN})|({TEMPLATE_TOKEN_PATTERN})|({TAG_PATTERN})"
)

TOKEN_RE = re.compile(r"(?:<|&lt;)\s*PH[_\s-]*(\d+)\s*(?:>|&gt;)", re.IGNORECASE)


class PlaceholderManager:
    """Manages tokenization and safe restoration of game control codes, tags, and formatting."""

    @classmethod
    def protect(cls, text: str) -> Tuple[str, List[Placeholder]]:
        """
        Replaces sensitive game tokens with <PH_1>, <PH_2>, etc.
        Returns the protected text and list of Placeholders.
        """
        if not text or not isinstance(text, str):
            return text, []

        placeholders: List[Placeholder] = []
        counter = 1

        def _repl(match: re.Match) -> str:
            nonlocal counter
            val = match.group(0)
            token = f"<PH_{counter}>"
            counter += 1

            if match.group(1):
                kind = "control-code"
            elif match.group(2):
                kind = "format"
            elif match.group(3):
                kind = "template"
            else:
                kind = "tag"

            placeholders.append(Placeholder(token=token, value=val, kind=kind))
            return token

        protected_text = COMBINED_PATTERN.sub(_repl, text)
        return protected_text, placeholders

    @classmethod
    def restore(cls, text: str, placeholders: List[Placeholder]) -> str:
        """
        Restores <PH_1>, <ph_1>, <PH_1 > back to the original game tokens.
        """
        if not text or not placeholders:
            return text

        token_map: Dict[str, str] = {
            str(i + 1): p.value for i, p in enumerate(placeholders)
        }

        def _repl(match: re.Match) -> str:
            idx = match.group(1)
            return token_map.get(idx, match.group(0))

        return TOKEN_RE.sub(_repl, text)

    @classmethod
    def validate(cls, text: str, placeholders: List[Placeholder]) -> bool:
        """
        Validates that all expected placeholders are preserved in translated text.
        """
        if not placeholders:
            return True
        if not text or not isinstance(text, str):
            return False
        found_indices = set(TOKEN_RE.findall(text))
        expected_indices = {str(i + 1) for i in range(len(placeholders))}
        return expected_indices.issubset(found_indices)
