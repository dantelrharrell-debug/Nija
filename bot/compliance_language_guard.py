"""
NIJA Compliance Language Guard - Financial Language Firewall

CRITICAL COMPLIANCE MODULE - Prevents use of forbidden financial language.

This module scans and enforces compliant language across:
    - Code comments and strings
    - UI text
    - Log messages
    - Documentation
    - Marketing materials

Forbidden language that triggers App Store rejection:
    ❌ "Profit promises"
    ❌ "Supplemental income"
    ❌ "AI trades for you"
    ❌ "Automatic money"
    ❌ And 50+ more...

Required language:
    ✅ "User-directed"
    ✅ "Independent trading"
    ✅ "No guarantees"
    ✅ "Risk of loss"

Author: NIJA Trading Systems
Version: 1.0
Date: February 2026
"""

import re
import os
import hashlib
import logging
from typing import Any, List, Dict, Mapping, Sequence, Tuple, Optional
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("nija.compliance_language_guard")


# Explicit disclaimer forms only ("does not guarantee profits"); a bare "not" is not
# enough because rhetorical questions such as "why not guarantee profit?" are promises.
_DISCLAIMER_NEGATIONS = ("does not", "do not", "did not", "will not", "cannot", "can not", "is not", "are not",
                         "doesn't", "don't", "can't", "won't", "isn't", "aren't",
                         "doesn’t", "don’t", "can’t", "won’t", "isn’t", "aren’t", "never", "no")
_DISCLAIMER_LOOKBEHIND = "".join(rf"(?<!\b{re.escape(n)}\s)" for n in _DISCLAIMER_NEGATIONS)


@dataclass
class ViolationInstance:
    """Represents a language compliance violation"""
    term: str
    context: str
    file_path: Optional[str] = None
    line_number: Optional[int] = None
    severity: str = "HIGH"  # HIGH, MEDIUM, LOW


class ComplianceLanguageGuard:
    """
    Financial Language Firewall - Ensures App Store compliance.

    Scans for forbidden terms and enforces compliant alternatives.
    """

    # FORBIDDEN TERMS - These will cause instant App Store rejection
    FORBIDDEN_TERMS = [
        # Return promises
        # Lookbehinds keep disclaimers such as "does not guarantee profits" compliant.
        _DISCLAIMER_LOOKBEHIND + r"\bguaranteed?\s+(profits?|returns?|income|gains?|money|roi)\b",
        r"\b(profits?|returns?|income|gains?|money)\s+(is\s+|are\s+)?guaranteed?\b",
        r"\bguaranteed?\s+to\s+(make|earn|generate)\b",
        r"\b100%\s+(win|profit|success|roi)\b",
        r"\b(cannot?|can'?t|can’t)\s+lose\b",
        r"\brisk-?free\b",
        r"\bno\s+risk\b",
        r"\bzero\s+risk\b",

        # Supplemental income claims
        r"\bpassive\s+income\b",
        r"\bmake\s+money\s+(while|when)\s+you\s+sleep\b",
        r"\bautomated?\s+income\b",
        r"\beffortless\s+(money|profit|income)\b",
        r"\bset\s+and\s+forget\b",
        r"\bset\s+it\s+and\s+forget\s+it\b",

        # Automatic trading without user control
        r"\bAI\s+trades?\s+for\s+you\b",
        r"\bauto-?trades?\s+for\s+you\b",
        r"\bbot\s+trades?\s+for\s+you\b",
        r"\bautomated?\s+trading\s+system\b",
        r"\bfully\s+automated?\b",
        r"\bcompletely\s+automated?\b",

        # Financial independence / get rich
        r"\bfinancial\s+freedom\b",
        r"\bget\s+rich\b",
        r"\bmake\s+you\s+rich\b",
        r"\bwealth\s+generation\b",
        r"\breplace\s+your\s+(job|income|salary)\b",
        r"\bquit\s+your\s+job\b",

        # Unrealistic claims
        r"\balways\s+(profitable|wins?|succeeds?)\b",
        r"\bnever\s+loses?\b",
        r"\bconsistent\s+(returns?|profits?|gains?)\b",
        r"\bsteady\s+(returns?|income|profit)\b",
        r"\bpredictable\s+(returns?|profit)\b",

        # Misleading percentage claims
        r"\b\d+%\s+(guaranteed|assured|certain)\b",
        r"\b100%\s+(accuracy|success)\b",

        # Investment advice
        r"\bwe\s+recommend\s+buying\b",
        r"\byou\s+should\s+buy\b",
        r"(?<!\bnot\s)(?<!\bnot\spersonalized\s)\binvestment\s+(advice|recommendation)\b",

        # Specific prohibited phrases
        r"\btoo\s+good\s+to\s+be\s+true\b",
        r"\bsecret\s+(strategy|formula|method)\b",
        r"\bholy\s+grail\b",
        r"\bproven\s+system\b",

        # Compounding/exponential claims
        r"\bexponential\s+growth\b",
        r"\bcompounding\s+returns?\b",
        r"\bdouble\s+your\s+money\b",
        r"\btriple\s+your\s+(investment|capital)\b",

        # Professional misrepresentation
        r"\bprofessional\s+trader\s+performance\b",
        r"\bhedge\s+fund\s+(returns?|performance)\b",
        r"\bbeat\s+the\s+market\b",

        # Urgency/scarcity tactics
        r"\blimited\s+time\s+offer\b",
        r"\bact\s+now\b",
        r"\bdon't\s+miss\s+out\b",
    ]

    # REQUIRED TERMS - These should appear in key locations
    REQUIRED_TERMS = [
        r"\buser-?directed\b",
        r"\bindependent\s+trading\b",
        r"\brisk\s+of\s+loss\b",
        r"\bno\s+guarantee",
        r"\bpast\s+performance.*not.*guarantee.*future\b",
        r"\bsolely\s+responsible\b",
    ]

    # COMPLIANT ALTERNATIVES
    COMPLIANT_ALTERNATIVES = {
        "profit promises": "potential for profit (with risk of loss)",
        "supplemental income": "user-directed trading activity",
        "AI trades for you": "AI-assisted signal generation requiring user approval",
        "automatic trading": "user-configured automated execution",
        "set and forget": "configurable strategy execution",
        "financial independence": "trading tool for independent investors",
        "get rich": "potential to generate returns (with substantial risk)",
        "always profitable": "designed to identify favorable risk/reward opportunities",
        "never loses": "includes stop-loss protection (losses still possible)",
        "consistent returns": "systematic approach to trading (results vary)",
        "return promises": "no return promises; past performance does not indicate future results",
    }

    def __init__(self):
        """Initialize compliance language guard"""
        self._compiled_forbidden = [
            (pattern, re.compile(pattern, re.IGNORECASE))
            for pattern in self.FORBIDDEN_TERMS
        ]
        self._compiled_required = [
            (pattern, re.compile(pattern, re.IGNORECASE))
            for pattern in self.REQUIRED_TERMS
        ]

    def scan_text(self, text: str, context: str = "unknown") -> List[ViolationInstance]:
        """
        Scan text for forbidden terms.

        Args:
            text: Text to scan
            context: Context description (e.g., "UI button", "README.md")

        Returns:
            List of violation instances
        """
        violations = []

        for pattern_str, pattern in self._compiled_forbidden:
            matches = pattern.finditer(text)
            for match in matches:
                # Get surrounding context
                start = max(0, match.start() - 40)
                end = min(len(text), match.end() + 40)
                surrounding = text[start:end]

                violations.append(ViolationInstance(
                    term=match.group(0),
                    context=f"...{surrounding}...",
                    severity="HIGH"
                ))

        return violations

    def scan_file(self, file_path: str) -> List[ViolationInstance]:
        """
        Scan a file for forbidden terms.

        Args:
            file_path: Path to file to scan

        Returns:
            List of violation instances with file/line info
        """
        violations = []

        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                for line_num, line in enumerate(f, 1):
                    line_violations = self.scan_text(line, f"File: {file_path}")
                    for v in line_violations:
                        v.file_path = file_path
                        v.line_number = line_num
                        violations.append(v)
        except Exception as e:
            logger.error(f"Error scanning {file_path}: {e}")

        return violations

    def scan_directory(
        self,
        directory: str,
        extensions: Optional[List[str]] = None,
        exclude_dirs: Optional[List[str]] = None
    ) -> List[ViolationInstance]:
        """
        Recursively scan directory for forbidden terms.

        Args:
            directory: Directory to scan
            extensions: File extensions to scan (default: .py, .md, .txt, .json)
            exclude_dirs: Directories to exclude (default: .git, __pycache__, node_modules)

        Returns:
            List of all violations found
        """
        if extensions is None:
            extensions = ['.py', '.md', '.txt', '.json', '.yaml', '.yml', '.html', '.js']
        if exclude_dirs is None:
            exclude_dirs = ['.git', '__pycache__', 'node_modules', 'venv', '.env']

        all_violations = []

        for root, dirs, files in os.walk(directory):
            # Exclude certain directories
            dirs[:] = [d for d in dirs if d not in exclude_dirs]

            for file in files:
                if any(file.endswith(ext) for ext in extensions):
                    file_path = os.path.join(root, file)
                    violations = self.scan_file(file_path)
                    all_violations.extend(violations)

        return all_violations

    def check_required_terms(self, text: str) -> Dict[str, bool]:
        """
        Check if required compliant terms are present.

        Args:
            text: Text to check

        Returns:
            Dict mapping required term patterns to whether they were found
        """
        results = {}

        for pattern_str, pattern in self._compiled_required:
            results[pattern_str] = bool(pattern.search(text))

        return results

    def suggest_alternative(self, forbidden_term: str) -> Optional[str]:
        """
        Suggest compliant alternative for a forbidden term.

        Args:
            forbidden_term: The forbidden term found

        Returns:
            Suggested compliant alternative, or None if no specific suggestion
        """
        term_lower = forbidden_term.lower()

        for forbidden, alternative in self.COMPLIANT_ALTERNATIVES.items():
            if forbidden in term_lower:
                return alternative

        return None

    def generate_report(self, violations: List[ViolationInstance]) -> str:
        """
        Generate a human-readable compliance report.

        Args:
            violations: List of violations

        Returns:
            Formatted report string
        """
        if not violations:
            return "✅ No compliance violations found!"

        report = f"\n{'=' * 80}\n"
        report += "🚨 COMPLIANCE LANGUAGE VIOLATIONS DETECTED\n"
        report += f"{'=' * 80}\n\n"
        report += f"Total violations: {len(violations)}\n"
        report += "These terms will likely cause App Store rejection.\n\n"

        # Group by file
        by_file = {}
        for v in violations:
            file_key = v.file_path or "Direct text scan"
            if file_key not in by_file:
                by_file[file_key] = []
            by_file[file_key].append(v)

        for file_path, file_violations in by_file.items():
            report += f"\n📄 {file_path}\n"
            report += "-" * 80 + "\n"

            for v in file_violations:
                line_info = f"Line {v.line_number}: " if v.line_number else ""
                report += f"  ❌ {line_info}{v.term}\n"
                report += f"     Context: {v.context}\n"

                suggestion = self.suggest_alternative(v.term)
                if suggestion:
                    report += f"     ✅ Suggested: {suggestion}\n"

                report += "\n"

        report += "=" * 80 + "\n"
        report += "⚠️  CRITICAL: Fix these violations before App Store submission!\n"
        report += "=" * 80 + "\n"

        return report


# Global singleton instance
_compliance_guard: Optional[ComplianceLanguageGuard] = None


def get_compliance_guard() -> ComplianceLanguageGuard:
    """Get the global compliance language guard instance (singleton)"""
    global _compliance_guard

    if _compliance_guard is None:
        _compliance_guard = ComplianceLanguageGuard()

    return _compliance_guard


def check_text_compliance(text: str, context: str = "unknown") -> Tuple[bool, List[ViolationInstance]]:
    """
    Quick check if text is compliant.

    Returns:
        Tuple of (is_compliant, violations)
    """
    guard = get_compliance_guard()
    violations = guard.scan_text(text, context)
    return (len(violations) == 0, violations)


# ---------------------------------------------------------------------------
# NIJA brand voice review (draft-only). Canonical text and examples live in
# docs/brand/; this reuses the forbidden-term firewall above instead of a
# second compliance system.
# ---------------------------------------------------------------------------

BRAND_STANDARD = {
    "title": "NIJA AI Trading — Master Brand Voice and Marketing Standard",
    "version": "1.0",
    "date": "2026-12-07",
    "path": "docs/brand/NIJA_AI_Trading_Master_Brand_Voice_and_Marketing_Standard_v1.0.txt",
    # Repository copy (UTF-8, LF); the supplied attachment hashed differently only by BOM/CRLF.
    "sha256": "84f5948195b8bff587ad14b15c30ccc8304f99fca2adb08cb8239c3986a0c0f2",  # pragma: allowlist secret
    "source_attachment_sha256": "5b6faba7f1a039b18b062bd9bac6390425b3b28f30a632be64ce353ce9542c4d",  # pragma: allowlist secret
}

BRAND_APPROVED_PHRASES = (
    "Build financial knowledge",
    "Learn before you trade",
    "Understand and manage risk",
    "Develop financial confidence",
    "Make informed decisions",
)

# Channel -> (tone, risk context required, CTA count required, (min, max) words, (min, max) sentences)
BRAND_CHANNELS: Dict[str, Dict[str, Any]] = {
    "website": {"tone": "precise and transparent", "risk": True, "ctas": 1, "words": None, "sentences": None},
    "email": {"tone": "professional and approachable", "risk": True, "ctas": 1, "words": (100, 180), "sentences": None},
    "social": {"tone": "energetic and educational", "risk": True, "ctas": 1, "words": None, "sentences": (3, 5)},
    "product": {"tone": "precise and transparent", "risk": True, "ctas": None, "words": None, "sentences": None},
    "education": {"tone": "disciplined educator; plain language", "risk": True, "ctas": None,
                  "words": None, "sentences": None},
    "support": {"tone": "calm, empathetic, factual", "risk": False, "ctas": None, "words": None, "sentences": None},
    "review_response": {"tone": "appreciative and conversational", "risk": False, "ctas": None,
                        "words": None, "sentences": None},
    "influencer": {"tone": "professional and mission-led", "risk": True, "ctas": 1, "words": None, "sentences": None},
}

# Claims that need verified evidence NIJA does not currently have.
BRAND_UNSUPPORTED_CLAIMS = (
    r"\b(live|automated|auto)\s+trading\s+(is\s+)?(now\s+)?(available|live|open|enabled)\b",
    r"\b(connect|link)\s+your\s+(broker|brokerage|exchange)\s+(now|today)\b",
    r"\b(sec|finra|cftc|nfa)[-\s](registered|approved|certified|licensed)\b",
    r"\bcertified\s+(trader|trading\s+(system|bot|platform|algorithm))\b",
    r"\bproduct[-\s]market\s+fit\s+(is\s+)?(achieved|reached|proven|confirmed)\b",
    r"\b(i|we|members?|students?|customers?|users?)\s+(made|earned|turned|profited)\s+\$\s?\d",
    r"\b\d{1,3}(\.\d+)?\s?%\s+(win\s+rate|monthly\s+returns?|returns?|accuracy)\b",
)

BRAND_PRESSURE_LANGUAGE = (
    r"\blast\s+chance\b",
    r"\bhurry\b",
    r"\bbefore\s+it'?s\s+too\s+late\b",
    r"\bonly\s+\d+\s+(spots?|seats?|places?)\s+(left|remaining)\b",
    r"\bexpires?\s+(tonight|today|in\s+\d+\s+(hours?|minutes?))\b",
    r"\byou'?ll\s+regret\b",
)

BRAND_DISRESPECTFUL_LANGUAGE = (
    r"\byou\s+people\b",
    r"\bthose\s+people\b",
    r"\bdumb\s+money\b",
    r"\bidiot[-\s]proof\b",
    r"\bfor\s+dummies\b",
    r"\bghetto\b",
)

BRAND_RISK_CONTEXT = (
    r"\brisk\b",
    r"(?<!stop-)(?<!stop\s)\bloss(es)?\b",
    r"\blose\b",
    r"\bnot\s+(personalized\s+)?(financial|investment)\s+advice\b",
    r"\bno\s+guarantee",
    r"\bdoes\s+not\s+guarantee\b",
)

BRAND_MAX_SENTENCE_WORDS = 30

_BRAND_COMPILED = {
    name: [re.compile(pattern, re.IGNORECASE) for pattern in patterns]
    for name, patterns in (
        ("unsupported_claims", BRAND_UNSUPPORTED_CLAIMS),
        ("pressure_language", BRAND_PRESSURE_LANGUAGE),
        ("disrespectful_language", BRAND_DISRESPECTFUL_LANGUAGE),
        ("risk_context", BRAND_RISK_CONTEXT),
    )
}


def brand_content_sha256(text: str) -> str:
    """Return the digest an approval record must bind to."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _brand_matches(name: str, text: str) -> List[str]:
    return [match.group(0) for pattern in _BRAND_COMPILED[name] for match in pattern.finditer(text)]


def review_brand_copy(
    text: str,
    channel: str,
    ctas: Optional[Sequence[str]] = None,
    approval: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Review draft copy against the NIJA brand standard.

    Hard failures (forbidden financial language, unsupported claims, pressure or
    disrespectful language) return ``BLOCKED``. Style gaps return
    ``NEEDS_REVISION``. Otherwise the draft is ``READY_FOR_APPROVAL``. A draft is
    only ``publishable`` when an owner approval record binds to this exact text.
    These heuristics support human review; they do not replace it.
    """
    if channel not in BRAND_CHANNELS:
        raise ValueError(f"unknown brand channel: {channel}")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    rules = BRAND_CHANNELS[channel]
    words = re.findall(r"[A-Za-z0-9$%'’.-]+", text)
    sentences = [part for part in re.split(r"(?<=[.!?])\s+|\n+", text) if re.search(r"[A-Za-z]", part)]
    sentence_lengths = [len(re.findall(r"[A-Za-z0-9$%'’.-]+", part)) for part in sentences]

    cta_labels = [c for c in (ctas or []) if isinstance(c, str) and c.strip()]
    # CTA labels are part of the published copy, so they are scanned and approved with it.
    reviewed = "\n".join([text] + cta_labels)
    fields = [text] + cta_labels  # scanned separately so no match spans the body/CTA boundary
    findings: Dict[str, List[str]] = {
        "forbidden_language": [v.term for f in fields for v in get_compliance_guard().scan_text(f, f"brand:{channel}")],
        "unsupported_claims": [m for f in fields for m in _brand_matches("unsupported_claims", f)],
        "pressure_language": [m for f in fields for m in _brand_matches("pressure_language", f)],
        "disrespectful_language": [m for f in fields for m in _brand_matches("disrespectful_language", f)],
    }
    issues = [name for name, values in findings.items() if values]
    blocked = bool(issues)

    risk_present = bool(_brand_matches("risk_context", text))
    if rules["risk"] and not risk_present:
        issues.append("missing_risk_context")
    long_sentences = [length for length in sentence_lengths if length > BRAND_MAX_SENTENCE_WORDS]
    if long_sentences:
        issues.append("long_sentence")
    if rules["ctas"] is not None and (ctas is None or len(cta_labels) != rules["ctas"]):
        issues.append("cta_count")
    if rules["words"] and not rules["words"][0] <= len(words) <= rules["words"][1]:
        issues.append("word_count_out_of_range")
    if rules["sentences"] and not rules["sentences"][0] <= len(sentences) <= rules["sentences"][1]:
        issues.append("sentence_count_out_of_range")

    digest = brand_content_sha256(reviewed)
    approval_valid = bool(
        isinstance(approval, Mapping)
        and approval.get("approved") is True
        and isinstance(approval.get("approver"), str) and approval["approver"].strip()
        and isinstance(approval.get("approved_at"), str) and approval["approved_at"].strip()
        and approval.get("content_sha256") == digest
        and approval.get("standard_version") == BRAND_STANDARD["version"]
    )
    status = "BLOCKED" if blocked else ("NEEDS_REVISION" if issues else "READY_FOR_APPROVAL")
    return {
        "standard_version": BRAND_STANDARD["version"],
        "standard_sha256": BRAND_STANDARD["sha256"],
        "channel": channel,
        "tone": rules["tone"],
        "content_sha256": digest,
        "word_count": len(words),
        "sentence_count": len(sentences),
        "max_sentence_words": max(sentence_lengths, default=0),
        "risk_context_present": risk_present,
        "findings": findings,
        "issues": issues,
        "status": status,
        "approval_valid": approval_valid,
        "publishable": status == "READY_FOR_APPROVAL" and approval_valid,
    }


# Example usage and testing
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    print("\n=== Compliance Language Guard Test ===\n")

    guard = get_compliance_guard()

    # Test forbidden terms
    test_texts = [
        "Our AI trades for you with profit promises!",
        "Generate supplemental income while you sleep.",
        "This is a user-directed trading tool with risk of loss.",
        "Set and forget automated trading system.",
        "100% win rate guaranteed!",
    ]

    for i, text in enumerate(test_texts, 1):
        print(f"\nTest {i}: {text}")
        violations = guard.scan_text(text, f"Test {i}")

        if violations:
            print(f"  ❌ VIOLATIONS: {len(violations)}")
            for v in violations:
                print(f"     - {v.term}")
                suggestion = guard.suggest_alternative(v.term)
                if suggestion:
                    print(f"       Suggest: {suggestion}")
        else:
            print("  ✅ COMPLIANT")

    # Test directory scanning
    print("\n\n=== Scanning Current Directory ===")
    print("(This is a demo - would scan actual project files)")
