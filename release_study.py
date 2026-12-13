"""Build and validate a coherent research release using local inputs."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile

from archive_release import retain
from build_site import DEFAULT_OUTPUT, REPORT, ROOT, build
from make_extended_report import main as build_report
from research_audit import EVIDENCE, NGRAM_FILE, build_audit, extract, write_audit
from research_validation import write as write_validation
from followup_release import write as write_followup
from study_addendum import write as write_addendum
from quality_iteration import write as write_dictionary_validation
from dictionary_revision_results import write as write_dictionary_revision
from fulltext_holdout_results import write as write_fulltext_holdout
from expanded_fulltext_results import write as write_expanded_fulltext
from fulltext_rules_results import write as write_fulltext_rules
from semantic_results import write as write_semantic

def install(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pending", delete=False) as handle:
        pending = Path(handle.name)
    try:
        shutil.copyfile(source, pending)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def verify(site, release):
    manifest = json.loads((site / "release.json").read_bytes())
    with ZipFile(release) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != manifest["sha256"].keys() | {"release.json"}:
            raise ValueError("Повреждён или неполон архив веб-выпуска")
        if archive.read("release.json") != (site / "release.json").read_bytes():
            raise ValueError("Веб-выпуск и ZIP используют разные манифесты")
        for name, digest in manifest["sha256"].items():
            stored = (site / name).read_bytes()
            if hashlib.sha256(stored).hexdigest() != digest or stored != archive.read(name):
                raise ValueError(f"Контрольный хеш не совпал: {name}")
    return manifest


def main(folder, output, release, report, helper, index_path=None, validation_path=None, followup_path=None,
         extend_research=False, dictionary_validation=False, dictionary_revision=False, fulltext_cache=None,
         expanded_fulltext_cache=None, fulltext_rules_cache=None, semantic_cache=None):
    with tempfile.TemporaryDirectory(prefix="gdelt-study-") as name:
        stage = Path(name)
        evidence = stage / EVIDENCE
        shutil.copyfile(folder / EVIDENCE, evidence)
        shutil.copyfile(folder / "independent-checks.json", stage / "independent-checks.json")
        decisions = json.loads((folder / "research-audit-decisions.json").read_text(encoding="utf-8-sig"))
        pilot_file = folder / NGRAM_FILE
        pilot = json.loads(pilot_file.read_bytes()) if pilot_file.is_file() else None
        if index_path is None:
            index_path = stage / "index.json"
            extract(folder, index_path)
        index = json.loads(index_path.read_text(encoding="utf-8-sig"))
        with ZipFile(evidence) as archive:
            if archive.testzip() is not None:
                raise ValueError("Повреждён исходный ZIP доказательств")
            audit, blind = build_audit(archive, index, decisions, pilot)
        write_audit(evidence, audit, blind, pilot)
        if validation_path is not None:
            checks = json.loads(validation_path.read_bytes())
            if checks["run_id"] != audit["run_id"]:
                raise ValueError("Проверка устойчивости относится к другому исследованию")
            write_validation(evidence, checks)
        if followup_path is not None:
            followup = json.loads(followup_path.read_bytes())
            if followup["run_id"] != audit["run_id"]:
                raise ValueError("Новый контроль относится к другому исследованию")
            write_followup(evidence, followup)
        if extend_research:
            write_addendum(evidence, folder, ROOT)
        if dictionary_validation:
            write_dictionary_validation(evidence, folder, ROOT)
        if dictionary_revision:
            write_dictionary_revision(evidence, folder)
        if fulltext_cache is not None:
            write_fulltext_holdout(evidence, folder, fulltext_cache)
        if expanded_fulltext_cache is not None:
            write_expanded_fulltext(evidence, folder, expanded_fulltext_cache)
        if fulltext_rules_cache is not None:
            if expanded_fulltext_cache is None:
                raise ValueError("Для новой проверки требуется кэш предыдущей полнотекстовой проверки")
            write_fulltext_rules(evidence, folder, fulltext_rules_cache, expanded_fulltext_cache)
        if semantic_cache is not None:
            if fulltext_rules_cache is None:
                raise ValueError("Для семантического сравнения нужны результаты калибровочного контроля")
            write_semantic(evidence, folder, semantic_cache)
        staged_report = stage / report.name
        build_report(stage, staged_report, helper)
        temp_site, temp_release = stage / "site", stage / "site.zip"
        build(temp_site, temp_release, evidence, staged_report)
        manifest = verify(temp_site, temp_release)
        history = release.parent / "release-archive"
        if release.is_file():
            retain(release, history)
        retain(temp_release, history)
        install(evidence, folder / EVIDENCE)
        install(staged_report, report)
        install(temp_release, release)
        for entry in manifest["sha256"]:
            install(temp_site / entry, output / entry)
        install(temp_site / "release.json", output / "release.json")
        print(f"Published locally: audit {manifest['audit']} / {output}", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=ROOT / "data/extended")
    cli.add_argument("--site", type=Path, default=DEFAULT_OUTPUT)
    cli.add_argument("--zip", type=Path, default=ROOT / "dist/GDELT_Public_Site.zip")
    cli.add_argument("--report", type=Path, default=REPORT)
    cli.add_argument("--notes-helper", type=Path, help="Optional external footnote builder")
    cli.add_argument("--index", type=Path, help="Reuse a locally extracted archive index for the same study")
    cli.add_argument("--validation", type=Path, help="Include the validated research comparisons in this release")
    cli.add_argument("--followup", type=Path, help="Include the frozen-week and publisher checks")
    cli.add_argument("--extend-research", action="store_true", help="Include the new multiweek and publisher-panel evidence")
    cli.add_argument("--dictionary-validation", action="store_true", help="Include paired dictionary results and offline replay")
    cli.add_argument("--dictionary-revision", action="store_true", help="Include the second held-out dictionary comparison")
    cli.add_argument("--fulltext-cache", type=Path, help="Include reviewed publisher bodies saved by the paired control")
    cli.add_argument("--expanded-fulltext-cache", type=Path, help="Include the expanded paired control")
    cli.add_argument("--fulltext-rules-cache", type=Path, help="Include the independent validation of revised full-text rules")
    cli.add_argument("--semantic-cache", type=Path, help="Include the paired semantic control and precomputed local scores")
    args = cli.parse_args()
    main(args.data, args.site, args.zip, args.report, args.notes_helper, args.index, args.validation, args.followup,
         args.extend_research, args.dictionary_validation, args.dictionary_revision, args.fulltext_cache,
         args.expanded_fulltext_cache, args.fulltext_rules_cache, args.semantic_cache)
