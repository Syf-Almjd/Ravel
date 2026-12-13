"""
Ravel — Dynamic Policy Engine
Loads and applies security settings from a YAML file — without restarting the server.

This is what admins use to fine-tune the security pipeline in real-time.
They can adjust things like:
  - How sensitive the Guard should be (threat threshold)
  - When to trigger chain-of-thought reasoning (complexity threshold)
  - How many RAG results to retrieve
  - How strict the hallucination detection should be

The policy is stored in security_policy.yaml in the data directory and applied to config.py
at runtime. Changes take effect immediately — no restart needed.
"""

import logging
import os

import yaml  # PyYAML — parses YAML config files

import config

# Where the policy file lives: in the data directory, written with the default policy on first use
POLICY_FILE_PATH = os.path.join(config.DATA_DIR, "security_policy.yaml")

# Default policy — used if no policy file exists yet
DEFAULT_POLICY = """# Ravel security policy: each setting here is applied as soon as the policy is saved
version: 2.0.0
metadata:
  profile: Default Agent Guardrail Profile

guard_slm:
  threat_threshold: 0.50

ease_routing:
  trigger_complexity_threshold: 0.70

drag_rag:
  similarity_k: 3
  confidence_cutoff: 0.65

dola_decoding:
  hallucination_penalty: 0.30
"""

def load_policy_yaml() -> str:
    """Load the raw YAML policy string."""
    if not os.path.exists(POLICY_FILE_PATH):
        # Create default
        os.makedirs(os.path.dirname(POLICY_FILE_PATH), exist_ok=True)
        with open(POLICY_FILE_PATH, "w") as f:
            f.write(DEFAULT_POLICY)
        return DEFAULT_POLICY
    with open(POLICY_FILE_PATH) as f:
        return f.read()

# Each setting the policy can change: its section and key, the config constant it sets, its type and its range
SETTINGS = (
    ("guard_slm", "threat_threshold", "GUARD_CONFIDENCE_THRESHOLD", float, 0, 1),
    ("ease_routing", "trigger_complexity_threshold", "EASE_COT_THRESHOLD", float, 0, 1),
    ("drag_rag", "similarity_k", "RAG_TOP_K", int, 1, 50),
    ("drag_rag", "confidence_cutoff", "RAG_MIN_RELEVANCE", float, 0, 1),
    ("dola_decoding", "hallucination_penalty", "DOLA_HALLUCINATION_RATIO", float, 0, 1),
)


# Sections that describe the policy and set nothing
DESCRIPTIONS = ("version", "metadata")


def not_applied(parsed: dict) -> list[str]:
    """The settings in a parsed policy that the server does not apply, as section.key, sorted."""
    applied = {(section, key) for section, key, *_ in SETTINGS}
    found = []
    for section, values in parsed.items():
        if section in DESCRIPTIONS:
            continue
        if section not in {section for section, _ in applied}:
            found.append(str(section))
            continue
        found += [f"{section}.{key}" for key in values or {} if (section, key) not in applied]
    return sorted(found)


def parse_policy(yaml_content: str) -> dict:
    """Parse a YAML policy and check every setting it holds. Raises ValueError for one that can't be applied."""
    try:
        parsed = yaml.safe_load(yaml_content)
    except yaml.YAMLError as e:
        raise ValueError(str(e)) from e
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("the policy must be a mapping of sections")
    for section, key, _, kind, low, high in SETTINGS:
        values = parsed.get(section)
        if values is None:
            continue
        if not isinstance(values, dict):
            raise ValueError(f"{section} must be a mapping of settings")
        if key not in values:
            continue
        value = values[key]
        # A whole number is a number too; true and false are not, and NaN is inside no range
        is_number = type(value) is int or (kind is float and type(value) is float)
        if not is_number or not low <= value <= high:
            what = "a whole number" if kind is int else "a number"
            raise ValueError(f"{section}.{key} must be {what} from {low} to {high}")
    return parsed


def save_policy_yaml(yaml_content: str):
    """Check a YAML policy, then save it and apply it. A policy that fails the check, or that holds a setting the
    server does not apply, changes nothing."""
    parsed = parse_policy(yaml_content)
    unknown = not_applied(parsed)
    if unknown:
        raise ValueError(f"Ravel does not apply these settings: {', '.join(unknown)}")
    # Save to file
    os.makedirs(os.path.dirname(POLICY_FILE_PATH), exist_ok=True)
    with open(POLICY_FILE_PATH, "w") as f:
        f.write(yaml_content)
    # Apply to config
    apply_policy_to_runtime(parsed)
    return parsed

def apply_policy_to_runtime(parsed_policy: dict):
    """Dynamically update config.py constants from a parsed policy dict."""
    for section, key, constant, kind, _, _ in SETTINGS:
        values = (parsed_policy or {}).get(section) or {}
        if key in values:
            setattr(config, constant, kind(values[key]))

def init_policy():
    """Initial loading of policy on application startup. A policy file that fails the check is not applied; one that
    holds settings the server does not apply has the others applied, and those named in a warning."""
    log = logging.getLogger("ravel")
    try:
        parsed = parse_policy(load_policy_yaml())
    except (OSError, ValueError) as e:
        log.error("The security policy was not applied: %s", e)
        return
    apply_policy_to_runtime(parsed)
    unknown = not_applied(parsed)
    if unknown:
        # A policy saved by an earlier version: keep what is applied, so that it can be saved again unchanged
        applied = {section for section, *_ in SETTINGS}
        kept = {}
        for section, values in parsed.items():
            if section in DESCRIPTIONS:
                kept[section] = values
            elif section in applied:
                values = {key: value for key, value in (values or {}).items() if f"{section}.{key}" not in unknown}
                if values:
                    kept[section] = values
        try:
            with open(POLICY_FILE_PATH, "w") as f:
                f.write(yaml.safe_dump(kept, sort_keys=False))
        except OSError as e:
            # A read-only file or mount: the settings that are applied stay applied, and the server starts
            log.warning(
                "Ravel does not apply these settings in %s, and could not remove them (%s): %s. The other settings "
                "are applied. Remove these from the file by hand, or make it writable so that the server removes "
                "them at its next start.",
                POLICY_FILE_PATH, e.strerror or e, ", ".join(unknown),
            )
            return
        log.warning("Removed from the security policy, as Ravel does not apply them: %s", ", ".join(unknown))
