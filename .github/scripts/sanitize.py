#!/usr/bin/env python3
"""Bereinigte Kopien der ESPHome-Projektdateien erzeugen.

Entfernt alle Verweise auf Secrets sowie Passwörter und WLAN-Zugangsdaten,
damit die Dateien z. B. die Anforderungen von devices.esphome.io erfüllen.
Bearbeitet nur die Haupt-YAML und die YAMLs unter examples/.

Haupt-YAML (in dieser Reihenfolge):
  1. MAIN_YAML aus der Umgebung (streng: fehlt die Datei, bricht das Skript ab)
  2. esphome/<Besitzer>/<Repository-Name>.yaml, dann esphome/<Repository-Name>.yaml
  3. die einzige YAML unterhalb von esphome/ (auch in Unterordnern), die einen
     Top-Level-Schlüssel `esphome:` enthält

In MAIN_YAML werden ${GITHUB_REPOSITORY}, ${GITHUB_REPOSITORY_OWNER},
${GITHUB_REF_NAME}, ${GITHUB_SHA} und ${REPO_NAME} ersetzt (REPO_NAME ist der
Repository-Name ohne Besitzer). Die Ersetzung macht das Skript selbst: Werte im
`env:`-Block eines Workflows werden von GitHub und der Shell NICHT aufgelöst.

Aufruf:  python3 .github/scripts/sanitize.py <Quellordner> <Zielordner>
         MAIN_YAML=esphome/${REPO_NAME}.yaml python3 ... (optional)
"""
import os
import pathlib
import re
import shutil
import sys

if len(sys.argv) != 3:
    sys.exit("Aufruf: sanitize.py <Quellordner> <Zielordner>")

SRC = pathlib.Path(sys.argv[1]).resolve()
OUT = pathlib.Path(sys.argv[2]).resolve()

REPO = os.environ.get("GITHUB_REPOSITORY", "")      # "besitzer/name"
REPO_NAME = REPO.split("/")[-1]                      # "name"
EXAMPLES_DIR = os.environ.get("EXAMPLES_DIR", "examples")
SKIP_FILES = {"secrets.yaml", "secrets.yml"}

## Nur diese Platzhalter werden ersetzt. ESPHome-Substitutionen wie
## ${devicename} bleiben dadurch unangetastet.
_PLACEHOLDERS = {
    "GITHUB_REPOSITORY": REPO,
    "GITHUB_REPOSITORY_OWNER": os.environ.get("GITHUB_REPOSITORY_OWNER", ""),
    "GITHUB_REF_NAME": os.environ.get("GITHUB_REF_NAME", ""),
    "GITHUB_SHA": os.environ.get("GITHUB_SHA", ""),
    "REPO_NAME": REPO_NAME,
}
_PLACEHOLDER_RE = re.compile(r"\$\{(" + "|".join(_PLACEHOLDERS) + r")\}")


def expand(text):
    """Ersetzt nur die bekannten Platzhalter; leere Werte bleiben als Platzhalter stehen."""
    return _PLACEHOLDER_RE.sub(
        lambda m: _PLACEHOLDERS[m.group(1)] or m.group(0), text)


def find_main_yaml():
    explicit = os.environ.get("MAIN_YAML", "").strip()
    if explicit:
        path = pathlib.Path(expand(explicit))
        if not (SRC / path).is_file():
            sys.exit(f"MAIN_YAML nicht gefunden: {path} (aus '{explicit}')")
        return path

    for name in (REPO, REPO_NAME):
        if name:
            guess = pathlib.Path("esphome") / f"{name}.yaml"
            if (SRC / guess).is_file():
                return guess

    found = [
        p.relative_to(SRC)
        for p in sorted((SRC / "esphome").rglob("*.y*ml"))
        if p.name not in SKIP_FILES
        and re.search(r"^esphome:", p.read_text(encoding="utf-8"), re.M)
    ]
    if len(found) == 1:
        return found[0]
    sys.exit("Haupt-YAML nicht eindeutig. Setze MAIN_YAML. Gefunden: "
             + (", ".join(map(str, found)) or "nichts"))


MAIN_YAML = find_main_yaml()
print(f"Haupt-YAML: {MAIN_YAML}")

## Wird unverändert kopiert, weil die bereinigte Haupt-YAML es zum Bauen braucht
COPY_PATHS = [
    "esphome/eink_header.h",
    "esphome/fonts",
    "esphome/audio",
    "LICENSE",
    #"THIRD_PARTY.md",
]

KEY_RE = re.compile(r"^(\s*(?:-\s+)*)([A-Za-z0-9_\-]+)\s*:(.*)$")


def sanitize(text):
    nodes, stack = [], []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            ## Kommentare mit Verweis auf Secrets entfallen
            if "!secret" not in line:
                nodes.append(dict(t=line, keep=True, parent=None,
                                  block=False, touched=False))
            continue
        m = KEY_RE.match(line)
        if not m:
            nodes.append(dict(t=line, keep=True,
                              parent=stack[-1][2] if stack else None,
                              block=False, touched=False))
            continue
        level = len(m.group(1))
        key, val = m.group(2), m.group(3).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent_idx = stack[-1][2] if stack else None
        parent_key = stack[-1][1] if stack else None
        drop = (
            key in ("password", "psk", "passphrase")
            or "!secret" in val
            or (key == "ssid" and parent_key == "wifi")
            or (key == "username" and parent_key == "auth")
            or (key == "key" and parent_key == "encryption")
        )
        idx = len(nodes)
        nodes.append(dict(t=line, keep=not drop, parent=parent_idx,
                          block=(val == "" or val.startswith("#")),
                          touched=False))
        if drop and parent_idx is not None:
            nodes[parent_idx]["touched"] = True
        elif not drop and val == "":
            stack.append((level, key, idx))

    ## Leer gewordene Unterblöcke entfernen (oberste Schlüssel bleiben)
    kids = [0] * len(nodes)
    for n in nodes:
        if n["keep"] and n["parent"] is not None:
            kids[n["parent"]] += 1
    for i in range(len(nodes) - 1, -1, -1):
        n = nodes[i]
        if (n["keep"] and n["block"] and n["touched"]
                and n["parent"] is not None and kids[i] == 0):
            n["keep"] = False
            kids[n["parent"]] -= 1
            nodes[n["parent"]]["touched"] = True
    return "\n".join(n["t"] for n in nodes if n["keep"]) + "\n"


## --- Zu bereinigende Dateien: Haupt-YAML und examples/ ---------------------
targets = [MAIN_YAML]
examples = SRC / EXAMPLES_DIR
if examples.is_dir():
    targets += [
        p.relative_to(SRC)
        for p in sorted(examples.rglob("*"))
        if p.is_file() and p.suffix in (".yaml", ".yml")
        and p.name not in SKIP_FILES
    ]

for rel in targets:
    source = SRC / rel
    if not source.is_file():
        sys.exit(f"Datei fehlt: {rel}")
    target = OUT / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(sanitize(source.read_text(encoding="utf-8")),
                      encoding="utf-8")
    print(f"bereinigt: {rel}")

## --- Dateien, die unverändert mitgehen -------------------------------------
for item in COPY_PATHS:
    p, t = SRC / item, OUT / item
    if p.is_dir():
        shutil.copytree(p, t, dirs_exist_ok=True)
        print(f"kopiert:   {item}/")
    elif p.is_file():
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, t)
        print(f"kopiert:   {item}")

(OUT / "README.md").write_text(
    "# sanitized\n\n"
    "Automatisch erzeugt. Nicht von Hand bearbeiten.\n"
    "Enthält keine WLAN-Zugangsdaten, Passwörter oder Verweise auf Secrets.\n",
    encoding="utf-8",
)

## Pfad der Haupt-YAML für spätere Workflow-Schritte bereitstellen
## (Schritt braucht `id:`; Zugriff: steps.<id>.outputs.main_yaml)
if os.environ.get("GITHUB_OUTPUT"):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
        fh.write(f"main_yaml={MAIN_YAML}\n")
