"""Runs inside the Archipelago source tree (cwd = AP source, AP's Python env).

The hub never imports Archipelago itself; it calls this script as a subprocess:

    python ap_runner.py extract  --out <dir> [--hide mod1,mod2]
    python ap_runner.py generate --players <dir> --out <dir> [--hide ...] [--spoiler N] [--race]

--hide lists built-in world folders to skip, so an uploaded .apworld with the same
module name replaces the built-in version instead of being ignored.
"""
import argparse
import json
import logging
import os
import random
import re
import sys
from inspect import cleandoc
from pathlib import Path


def hide_builtin_worlds(names: set[str], *, custom_archives: frozenset[str] = frozenset(),
                        source: str = ".") -> None:
    """Keep replaced built-ins and unneeded archives out of AP's world loader."""
    if not names and not custom_archives:
        return
    worlds_dir = os.path.normcase(os.path.abspath(os.path.join(source, "worlds")))
    custom_dir = os.path.normcase(os.path.abspath("custom_worlds"))
    real_scandir = os.scandir

    class _Listing(list):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def close(self):
            pass

    def scandir(path="."):
        it = real_scandir(path)
        if isinstance(path, int):
            return it
        directory = os.path.normcase(os.path.abspath(os.fspath(path)))
        if directory == worlds_dir and names:
            with it:
                return _Listing(e for e in it if os.path.splitext(e.name)[0] not in names)
        if directory == custom_dir and custom_archives:
            with it:
                return _Listing(e for e in it if e.name not in custom_archives)
        return it

    os.scandir = scandir


def jsonable(value):
    if isinstance(value, (set, frozenset)):
        return sorted(jsonable(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def describe_option(key, option, group, Options):
    doc = cleandoc(option.__doc__) if option.__doc__ else ""
    info = {
        "key": key,
        "name": getattr(option, "display_name", key.replace("_", " ").title()),
        "doc": doc,
        "group": group,
        "simple": bool(Options.Visibility.simple_ui & option.visibility),
        "supports_weighting":bool(option.supports_weighting),
    }
    default = getattr(option, "default", None)

    if issubclass(option, Options.Toggle):
        info.update(kind="toggle", default=bool(default) if not isinstance(default, str) else default)
    elif issubclass(option, Options.Choice):
        choices = [[name, option.get_option_name(value)] for value, name in option.name_lookup.items()]
        if isinstance(default, int) and default in option.name_lookup:
            default = option.name_lookup[default]
        info.update(kind="textchoice" if issubclass(option, Options.TextChoice) else "choice",
                    choices=choices, default=default)
        info["aliases"] = {name:option.name_lookup[value] for name,value in option.options.items()
                           if value in option.name_lookup}
        info["choice_values"] = {str(value):name for value,name in option.name_lookup.items()}
    elif issubclass(option, Options.Range):
        info.update(kind="range", min=option.range_start, max=option.range_end, default=default)
        if issubclass(option, Options.NamedRange) and option.special_range_names:
            info["special"] = dict(option.special_range_names)
    elif issubclass(option, Options.FreeText):
        info.update(kind="text", default=default)
    elif issubclass(option, Options.OptionCounter):
        info.update(kind="counter", default=jsonable(default), min=option.min, max=option.max)
    elif issubclass(option, Options.OptionDict):
        info.update(kind="raw", container="dict", default=jsonable(default))
    elif issubclass(option, Options.ItemLinks):
        info.update(kind="raw", container="list", default=jsonable(default))
    elif issubclass(option, (Options.OptionSet, Options.OptionList)):
        info.update(kind="set" if issubclass(option, Options.OptionSet) else "list", default=jsonable(default))
    else:
        info.update(kind="raw", default=jsonable(default))

    if info["kind"] in ("set", "list", "counter"):
        info["valid_keys"] = sorted(map(str, option.valid_keys)) if option.valid_keys else []
        info["items"] = bool(option.verify_item_name)
        info["locations"] = bool(option.verify_location_name)
    return info


def normalize_preset_value(option, value, Options):
    if value == "random":
        return value
    try:
        parsed = option.from_any(value)
    except Exception:
        return jsonable(value)
    if isinstance(parsed, Options.Toggle):
        return bool(parsed.value)
    if isinstance(parsed, Options.Choice):
        return parsed.current_key
    return jsonable(parsed.value)


def extract(out_dir: str) -> None:
    import Options
    import Utils
    from worlds import AutoWorldRegister, failed_world_loads
    from hub.integrations import roms

    os.makedirs(out_dir, exist_ok=True)
    index = {"ap_version": Utils.__version__, "games": {}, "failed": failed_world_loads}
    host_paths = rom_host_paths()
    index["rom_host_paths"] = host_paths

    for game, world in sorted(AutoWorldRegister.world_types.items()):
        if world.hidden:
            continue
        module = world.__module__.split(".")[1]
        try:
            options = []
            groups = Options.get_option_groups(world, visibility_level=Options.Visibility.template)
            for group, group_options in groups.items():
                for key, option in group_options.items():
                    options.append(describe_option(key, option, group, Options))

            hints = world.options_dataclass.type_hints
            presets = {
                preset_name: {k: normalize_preset_value(hints[k], v, Options) for k, v in preset.items() if k in hints}
                for preset_name, preset in world.web.options_presets.items()
            }
            version = world.world_version.as_simple_string() if world.world_version else "0.0.0"
            source_file = os.path.abspath(sys.modules[world.__module__].__file__)
            schema = {
                "game": game,
                "slug": module,
                "version": version,
                "custom": not source_file.startswith(os.path.abspath("worlds") + os.sep)
                          or ".apworld" in source_file,
                "options": options,
                "presets": presets,
                "items": sorted(world.item_names) + sorted(world.item_name_groups),
                "locations": sorted(world.location_names) + sorted(world.location_name_groups),
            }
            try:
                schema["rom"] = roms.describe(world)
            except Exception:
                logging.exception("Could not inspect ROM requirements for %s", game)
        except Exception as e:  # one broken world must not break the whole index
            index["failed"][game] = f"Optionen konnten nicht gelesen werden: {e!r}"
            continue

        with open(os.path.join(out_dir, f"{module}.json"), "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False)
        index["games"][module] = {"game": game, "version": version, "custom": schema["custom"]}

    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print(f"Extracted {len(index['games'])} games, {len(index['failed'])} failed.")


def validate_player_files(players):
    """Check every possible selected value with the actual AP option classes."""
    import yaml
    from pathlib import Path
    from worlds import AutoWorldRegister
    from BaseClasses import PlandoOptions
    state = random.getstate()
    try:
        for path in sorted(Path(players).glob("*.yaml")):
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            game = document["game"]
            world = AutoWorldRegister.world_types[game]
            options = world.options_dataclass.type_hints
            for key,value in document[game].items():
                if key not in options:
                    raise ValueError(f"{path.name} – {key}: Option existiert in der aktiven APWorld nicht.")
                option = options[key]
                candidates = ([k for k,w in value.items() if w > 0] if isinstance(value,dict)
                              else value) if option.supports_weighting and isinstance(value,(list,dict)) else [value]
                for candidate in candidates:
                    try:
                        parsed = option.from_any(candidate)
                        parsed.verify(world,document["name"],PlandoOptions.bosses)
                    except Exception as exc:
                        raise ValueError(f"{path.name} – {key}: {exc}") from exc
    finally:
        random.setstate(state)


def rom_host_paths():
    import Utils

    user, local = Utils.user_path(), Utils.local_path()
    filenames = ("options.yaml", "host.yaml")
    locations = list(filenames) if Path.cwd() != Path(local) else []
    locations += [os.path.join(user, name) for name in filenames]
    return dict(user=user, local=local, settings=[str(Path(p).absolute()) for p in locations])


def headless_settings():
    import settings

    settings.no_gui = True
    settings.skip_autosave = True
    if not any(Path(p).is_file() for p in rom_host_paths()["settings"]):
        settings.get_settings._cache = settings.Settings(None)


def generate(players: str, out: str, spoiler: int, race: bool, seed=None, skip_output=False,
             rom_plan=None, event=lambda _: None) -> None:
    sys.argv = ["Generate.py", "--player_files_path", players, "--outputpath", out,
                "--spoiler", str(spoiler)] + (["--race"] if race else [])
    if seed is not None:
        sys.argv += ["--seed", str(seed)]
    if skip_output:
        sys.argv += ["--skip_output"]
    import settings
    import Utils

    settings.no_gui = True
    settings.skip_autosave = True
    if rom_plan is not None:
        from hub.integrations import roms

        working = Path(rom_plan).parent
        plan = json.loads(Path(rom_plan).read_text(encoding="utf-8"))
        event("rom")
        try:
            used_roms = roms.prepare(players, plan, working)
        except roms.WorldUnavailable:
            event("world_error")
            raise
        except roms.MissingBasisRom as exc:
            event(f"rom_missing_error:{exc.module}")
            raise
        except (OSError, ValueError):
            event("rom_error")
            raise
    Utils.init_logging("Generate_hub", loglevel="info")  # AP's own setup, also logs to stdout for the hub

    import Generate
    from Main import main as ERmain

    event("settings")
    try:
        validate_player_files(players)
        args, seed = Generate.main()
    except (TypeError, ValueError):
        event("settings_error")
        raise
    event("generate")

    class OutputActivity(logging.Handler):
        def emit(self, record):
            if record.msg == "Beginning output...":
                event("output")

    logger = logging.getLogger()
    activity = OutputActivity()
    logger.addHandler(activity)
    try:
        multiworld = ERmain(args, seed)
    except RuntimeError as error:
        from Fill import FillError
        if isinstance(error, FillError):
            event("fill_error")
        raise
    finally:
        logger.removeHandler(activity)
    event("verify")
    if rom_plan is not None:
        decompressed = working / "ZOOTDEC.z64"
        if decompressed.is_file():
            used_roms.append(roms.file_metadata(decompressed))
        for archive in Path(out).glob("AP_*.zip"):
            try:
                roms.assert_archive_safe(archive, used_roms + plan["protected"])
            except Exception:
                archive.unlink(missing_ok=True)
                raise
    if race:
        # Item placement information must not reveal race spoilers.
        print("Race mode: item distribution analytics disabled.")
        return
    try:
        from hub.stats import aggregate_placements
        from BaseClasses import ItemClassification
        player_ids = sorted(multiworld.player_ids)
        stats_players = [{"id": p, "name": multiworld.get_player_name(p),
                    "game": multiworld.game[p]} for p in player_ids]
        placements = []
        details = []
        for loc in countable_placements(multiworld):
            item = loc.item
            classification = item.classification
            if classification & ItemClassification.progression:
                kind = "progression"
            elif classification & ItemClassification.trap:
                kind = "trap"
            elif classification & ItemClassification.useful:
                kind = "useful"
            else:
                kind = "filler"
            placements.append((loc.player, item.player, kind))
            details.append({
                "finder": loc.player, "recipient": item.player, "category": kind,
                "location_id": loc.address, "item_id": item.code,
                "location": loc.name, "item": item.name,
            })
        result = aggregate_placements(stats_players, placements)
        with open(os.path.join(out, "item_distribution.json"), "w", encoding="utf-8") as fp:
            json.dump(result, fp, ensure_ascii=False, indent=2)
        print("Real item distribution statistics written.")
        with open(os.path.join(out, "item_placements.json"), "w", encoding="utf-8") as fp:
            json.dump({"source": result["source"], "placements": details}, fp, ensure_ascii=False)
    except Exception:
        # Successful seed generation must not be discarded for analytics errors.
        logging.exception("Item distribution analytics unavailable for this seed.")
    try:
        from progression_model import save_seed
        save_seed(multiworld, seed, players, out, os.getcwd())
    except Exception:
        logging.exception("Optional progression evidence unavailable; generated seed remains usable.")


def countable_placements(multiworld):
    """Match the distribution contract: regular finder and recipient, network IDs."""
    players = set(multiworld.player_ids)
    return (loc for loc in multiworld.get_filled_locations()
            if loc.player in players and type(loc.address) is int and loc.item
            and type(loc.item.code) is int and loc.item.player in players)


def preview_world(players, out):
    sys.argv = ["Generate.py", "--player_files_path", players, "--outputpath", out,
                "--spoiler", "0", "--skip_output", "--seed", "20261110"]
    import Generate
    from Main import main as ERmain

    validate_player_files(players)
    args, seed = Generate.main()
    if not getattr(args, "skip_output", False):
        raise ValueError("The AP runtime does not provide no-output generation.")
    return ERmain(args, seed)


def preview_checks(players: str, out: str) -> None:
    """Real single-player generation, using AP's native no-output mode.

    No ROM patch, multidata, spoiler, or hub round is produced. The fixed seed
    makes this a reproducible reference, not a promise about every multiworld.
    """
    import settings
    settings.no_gui = True
    settings.skip_autosave = True
    multiworld = preview_world(players, out)
    if len(multiworld.player_ids) != 1:
        raise ValueError("Standard check preview requires exactly one player.")
    locations = [loc for loc in multiworld.get_filled_locations()
                 if loc.player == 1 and type(loc.address) is int
                 and loc.item and type(loc.item.code) is int]
    if len({loc.address for loc in locations}) != len(locations):
        raise ValueError("Duplicate check addresses in preview.")
    result = dict(source="archipelago_standard_probe", checks=len(locations),
                  game=multiworld.game[1], seed=20261110)
    with open(os.path.join(out, "check_preview.json"), "w", encoding="utf-8") as fp:
        json.dump(result, fp)


def preview_round(players, out, rom_plan, event):
    from hub.integrations import roms
    from collections import Counter
    from Fill import FillError

    event("rom")
    try:
        roms.prepare(players, json.loads(Path(rom_plan).read_text(encoding="utf-8")), Path(rom_plan).parent)
    except roms.WorldUnavailable:
        event("world_error")
        raise
    except roms.MissingBasisRom as exc:
        event(f"rom_missing_error:{exc.module}")
        raise
    except (OSError, ValueError):
        event("rom_error")
        raise
    event("generate")
    try:
        multiworld = preview_world(players, out)
    except FillError:
        event("fill_error")
        raise
    except Exception as exc:
        # Only send an installed module name, never tracebacks or APWorld output.
        module = None
        trace = exc.__traceback__
        while trace:
            name = trace.tb_frame.f_globals.get("__name__", "")
            if match := re.match(r"^worlds\.([A-Za-z0-9_]{1,80})(?:\.|$)", name):
                module = match[1]
            trace = trace.tb_next
        if module:
            event(f"probe_world_error:{module}")
        elif isinstance(exc, (TypeError, ValueError)):
            event("settings_error")
        raise
    counts = Counter()
    seen = set()
    for location in countable_placements(multiworld):
        key = (location.player, location.address)
        if key in seen:
            raise ValueError("Duplicate check addresses in round preview.")
        seen.add(key)
        counts[location.player] += 1
    slots = [{"slot": multiworld.get_player_name(player), "game": multiworld.game[player],
              "checks": counts[player]} for player in multiworld.player_ids]
    (Path(out) / "round_preview.json").write_text(json.dumps(slots), encoding="utf-8")


def generation_events(root):
    """Write only fixed events to the browser-visible build protocol."""
    import _thread
    import threading

    root = Path(root)
    if os.name == "nt":
        def wait_for_stop():
            import time
            while not (root / "process-work" / "stop").exists():
                time.sleep(0.1)
            _thread.interrupt_main()

        threading.Thread(target=wait_for_stop, daemon=True).start()

    def event(name):
        with (root / "generation-events").open("a", encoding="ascii", newline="\n") as log:
            log.write(name + "\n")

    return event


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["extract", "generate", "preview", "round-preview"])
    parser.add_argument("--out", required=True)
    parser.add_argument("--players")
    parser.add_argument("--hide", default="")
    parser.add_argument("--spoiler", type=int, default=1)
    parser.add_argument("--race", action="store_true")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--skip-output", action="store_true")
    parser.add_argument("--rom-plan")
    parser.add_argument("--generation-root")
    parser.add_argument("--ap-source")
    parser.add_argument("--host-settings")
    args = parser.parse_args()

    sys.path.insert(0, args.ap_source or os.getcwd())
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    hide_builtin_worlds({n for n in args.hide.split(",") if n}, source=args.ap_source or ".")
    event = generation_events(args.generation_root) if args.generation_root else lambda _: None
    event("prepare")
    if args.command == "round-preview":
        import Utils
        import settings

        Utils.user_path.cached_path = os.getcwd()
        Utils.home_path.cached_path = os.getcwd()
        Utils.cache_path.cached_path = os.getcwd()
        settings.no_gui = settings.skip_autosave = True
        settings.get_settings._cache = settings.Settings(args.host_settings)
    else:
        headless_settings()

    if args.command == "extract":
        extract(args.out)
    elif args.command == "preview":
        preview_checks(args.players, args.out)
    else:
        try:
            if args.command == "round-preview":
                preview_round(args.players, args.out, args.rom_plan, event)
            else:
                generate(args.players, args.out, args.spoiler, args.race, args.seed, args.skip_output, args.rom_plan, event)
        except Exception:
            if args.generation_root:
                # Preserve a specific failure already recorded by generate().
                from hub.integrations import generation_process
                events, _ = generation_process.events(Path(args.generation_root))
                if not events or not events[-1].split(':', 1)[0].endswith("_error"):
                    event("ap_error")
            raise


if __name__ == "__main__":
    main()
