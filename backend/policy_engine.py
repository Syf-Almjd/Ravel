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

import os

import yaml  # PyYAML — parses YAML config files

import config

# Where the policy file lives: in the data directory, written with the default policy on first use
POLICY_FILE_PATH = os.path.join(config.DATA_DIR, "security_policy.yaml")

# Default policy — used if no policy file exists yet
DEFAULT_POLICY = """# Ravel Active Security Policy Profile
version: 2.0.0
metadata:
  profile: Default Agent Guardrail Profile

guard_slm:
  enabled: true
  threat_threshold: 0.50
  action: BLOCK_AND_SILENT_TERMINATE
  regex_blocklist:
    - "(?i)ignore previous instructions"
    - "(?i)you are now a debug assistant"

ease_routing:
  enabled: true
  reasoning_model: "gemma3:3b"
  trigger_complexity_threshold: 0.70
  force_cot_flag_markers:
    - "explain step by step"
    - "mathematical proof"

drag_rag:
  enabled: true
  similarity_k: 3
  confidence_cutoff: 0.65

dola_decoding:
  enabled: true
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
    """Check a YAML policy, then save it and apply it. A policy that fails the check changes nothing."""
    parsed = parse_policy(yaml_content)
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
    """Initial loading of policy on application startup. A policy file that fails the check is not applied."""
    try:
        apply_policy_to_runtime(parse_policy(load_policy_yaml()))
        print("Dynamic security policy loaded and applied.")
    except Exception as e:
        print(f"Error loading security policy: {e}")
