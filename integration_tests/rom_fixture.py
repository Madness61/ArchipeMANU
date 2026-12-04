"""Build a test-only APWorld and a patch source from original synthetic bytes."""
import hashlib
import io
import json
import zipfile


def apworld(slug, game, number, *sources):
    hashes = [hashlib.md5(data, usedforsecurity=False).hexdigest() for data in sources]
    code = f"""
from pathlib import Path
import settings
from BaseClasses import Item, ItemClassification, Location, Region
from Options import PerGameCommonOptions
from worlds.AutoWorld import World
from worlds.Files import APDeltaPatch


class FixtureSettings(settings.Group):
    class BaseROM(settings.UserFilePath):
        md5s = {hashes!r}
        copy_to = {slug + ".bin"!r}

    class Executable(settings.UserFilePath):
        is_exe = True

    executable: Executable = Executable("unused.exe")
    rom_file: BaseROM = BaseROM(BaseROM.copy_to)


class FixturePatch(APDeltaPatch):
    game = {game!r}
    hash = {hashes[0]!r}
    patch_file_ending = {".ap" + slug!r}
    result_file_ending = ".bin"

    @classmethod
    def get_source_data(cls):
        return Path(FixtureWorld.settings.rom_file).read_bytes()


class FixtureWorld(World):
    game = {game!r}
    options_dataclass = PerGameCommonOptions
    settings: FixtureSettings
    item_name_to_id = {{"Victory": {number}}}
    location_name_to_id = {{"Goal": {number}}}

    def create_regions(self):
        menu = Region("Menu", self.player, self.multiworld)
        menu.locations.append(Location(self.player, "Goal", {number}, menu))
        self.multiworld.regions.append(menu)

    def create_item(self, name):
        return Item(name, ItemClassification.progression, {number}, self.player)

    def create_items(self):
        self.multiworld.itempool.append(self.create_item("Victory"))

    def set_rules(self):
        self.multiworld.completion_condition[self.player] = lambda state: state.has("Victory", self.player)

    def generate_output(self, output_directory):
        target = Path(output_directory) / self.multiworld.get_out_file_name_base(self.player)
        target.write_bytes(FixturePatch.get_source_data() + b"-patched")
        try:
            FixturePatch(str(target) + FixturePatch.patch_file_ending, player=self.player,
                         player_name=self.player_name, patched_path=str(target)).write()
        finally:
            target.unlink()
"""
    contents = io.BytesIO()
    with zipfile.ZipFile(contents, "w") as archive:
        archive.writestr(f"{slug}/__init__.py", code)
        archive.writestr(f"{slug}/archipelago.json",
                         json.dumps(dict(game=game, world_version="1.0.0", compatible_version=6)))
    return contents.getvalue()
