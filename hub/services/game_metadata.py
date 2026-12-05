"""Presentation overrides shared by the library, game pages and lobby."""
from io import BytesIO

from flask import g, has_app_context, has_request_context, url_for
from PIL import Image, ImageOps

from hub import db, game_catalog

COVER_LIMIT = 5 * 1024 * 1024
COVER_FORMATS = ("JPEG", "PNG", "WEBP")
TITLE_LIMIT = 120


def by_slug():
    if "game_metadata" not in g:
        g.game_metadata = {row["module"]: dict(row) for row in db.query("""
            SELECT module, title, description, genres, cover IS NOT NULL AS has_cover
            FROM game_metadata
            WHERE title<>'' OR description<>'' OR genres<>'[]' OR cover IS NOT NULL
        """)}
    return g.game_metadata


def display_name(slug, name):
    row = by_slug().get(slug, {}) if has_app_context() else {}
    return row.get("title") or game_catalog.display_name(slug, name)


def artwork(slug):
    if has_request_context() and by_slug().get(slug, {}).get("has_cover"):
        return {"url": url_for("community.game_cover", slug=slug)}
    return game_catalog.artwork(slug)


def validate_title(value):
    title = " ".join(value.split())
    if len(title) > TITLE_LIMIT or any(not char.isprintable() for char in title):
        raise ValueError("Der Spieltitel darf höchstens 120 Zeichen und nur druckbare Zeichen enthalten.")
    return title


def prepare_cover(file):
    if not file or not file.filename:
        raise ValueError("Bitte wähle eine Bilddatei aus.")
    data = file.stream.read(COVER_LIMIT + 1)
    if len(data) > COVER_LIMIT:
        raise ValueError("Das Titelbild darf höchstens 5 MiB groß sein.")
    try:
        with Image.open(BytesIO(data), formats=COVER_FORMATS) as source:
            if source.width * source.height > 25_000_000:
                raise ValueError("Das Titelbild darf höchstens 25 Megapixel haben.")
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1440, 900))
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
            output = BytesIO()
            image.save(output, "WEBP", quality=86, exif=b"", icc_profile=b"", xmp=b"")
            return output.getvalue()
    except Image.DecompressionBombError as exc:
        raise ValueError("Das Titelbild darf höchstens 25 Megapixel haben.") from exc
    except (OSError, SyntaxError) as exc:
        raise ValueError("Bitte lade ein gültiges JPG-, PNG- oder WebP-Bild hoch.") from exc
