"""Pictures over their life: what replacing, removing and losing one does to the figure, what a
thumbnail looks like, and what leaves the server with a public profile."""
import io
import sqlite3

import pytest
from PIL import ExifTags, Image

import ophir_figures
from conftest import MIKU, REM, picture_bytes, png_bytes, query
from ophir_figures import images

LINK = "https://shop.example/miku.png"
OTHER_LINK = "https://shop.example/anderes-bild.png"


@pytest.fixture(autouse=True)
def forget_dead_links():
    images._misses.clear()
    yield
    images._misses.clear()


def upload(client, payload, figure_id=MIKU, name="bild.png"):
    return client.post(f"/api/figures/{figure_id}/image", data={"file": (io.BytesIO(payload), name)}, content_type="multipart/form-data")


def full(client, figure_id=MIKU):
    return client.get(f"/images/figures/{figure_id}")


def thumbnail(client, figure_id=MIKU):
    answer = client.get(f"/images/figures/{figure_id}/thumb")
    assert (answer.status_code, answer.mimetype) == (200, "image/webp")
    return Image.open(io.BytesIO(answer.data))


def photo(orientation=1, size=(300, 200)):
    """A photo as a phone takes it: with the camera, the place and how it was held."""
    picture = Image.new("RGB", size, (200, 30, 60))
    picture.paste((30, 60, 200), (0, 0, size[0] // 2, size[1]))
    exif = Image.Exif()
    exif[ExifTags.Base.Model] = "Testkamera"
    exif[ExifTags.Base.Orientation] = orientation
    exif.get_ifd(ExifTags.IFD.GPSInfo).update({ExifTags.GPS.GPSLatitudeRef: "N", ExifTags.GPS.GPSLatitude: (1.0, 2.0, 3.0)})
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


def places_and_camera(payload):
    exif = Image.open(io.BytesIO(payload)).getexif()
    return dict(exif.get_ifd(ExifTags.IFD.GPSInfo)), exif.get(ExifTags.Base.Model)


# ---- Replacing and removing ---------------------------------------------------------------------

@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-6: lädt ein neuer Bild-Link nicht, ist auch das bisherige Bild der Figur weg")
@pytest.mark.parametrize("how", ["uploaded", "from a link"])
def test_a_new_link_that_does_not_load_leaves_the_picture(client, fake_fetch, how):
    fake_fetch.pages[LINK] = ("image/png", png_bytes())
    if how == "uploaded":
        upload(client, png_bytes())
    else:
        client.patch(f"/api/figures/{MIKU}", json={"image_url": LINK})
    assert full(client).data == png_bytes()
    answer = client.patch(f"/api/figures/{MIKU}", json={"image_url": OTHER_LINK}).get_json()
    assert answer["image_error"], "the failure is reported"
    assert full(client).data == png_bytes()


def test_a_new_link_brings_its_picture(client, fake_fetch):
    upload(client, png_bytes())
    fake_fetch.pages[OTHER_LINK] = ("image/png", png_bytes((1, 2, 3)))
    answer = client.patch(f"/api/figures/{MIKU}", json={"image_url": OTHER_LINK}).get_json()
    assert answer["image_error"] is None and full(client).data == png_bytes((1, 2, 3))


def test_saving_a_figure_leaves_its_uploaded_picture_alone(client, fake_fetch):
    query("UPDATE figures SET image_url=? WHERE id=?", (LINK, MIKU))
    upload(client, png_bytes())
    # The form sends the link it was opened with along with every other field.
    client.patch(f"/api/figures/{MIKU}", json={"description": "Neue Beschreibung", "image_url": LINK})
    assert full(client).data == png_bytes() and fake_fetch.requested == []


def test_a_picture_that_cannot_be_set_leaves_the_one_there_is(client, fake_fetch):
    upload(client, png_bytes())
    before = query("SELECT image_key,image_url FROM figures WHERE id=?", (MIKU,))
    fake_fetch.pages[LINK] = ("text/html", b"<html>Nicht gefunden</html>")
    assert client.post(f"/api/figures/{MIKU}/image", json={"url": LINK}).status_code == 400
    assert client.post(f"/api/figures/{MIKU}/image", json={"url": OTHER_LINK}).status_code == 400
    assert upload(client, b"kein Bild").status_code == 400
    assert client.post(f"/api/figures/{MIKU}/image", json={}).status_code == 400
    assert query("SELECT image_key,image_url FROM figures WHERE id=?", (MIKU,)) == before
    assert full(client).data == png_bytes()


def test_a_picture_two_figures_share_stays_with_the_other(client):
    upload(client, png_bytes(), MIKU)
    upload(client, png_bytes(), REM)
    assert client.delete(f"/api/figures/{MIKU}/image").get_json() == {"removed": True}
    assert full(client, MIKU).mimetype == "image/svg+xml"
    assert full(client, REM).data == png_bytes()


def test_a_figure_that_does_not_exist_has_no_picture(client):
    assert upload(client, png_bytes(), 999).status_code == 404
    assert client.delete("/api/figures/999/image").status_code == 404
    assert full(client, 999).status_code == 404


# ---- Lost and damaged files ---------------------------------------------------------------------

def lose(figure_id=MIKU):
    """The file is gone from the picture folder, as after restoring only the database."""
    key = query("SELECT image_key FROM figures WHERE id=?", (figure_id,))[0]["image_key"]
    for path in (images.IMAGE_DIR / key, *images.THUMB_DIR.glob(f"{key.split('.')[0]}*")):
        path.unlink(missing_ok=True)
    return key


def test_a_lost_file_is_fetched_again_from_its_link(client, fake_fetch):
    payload = png_bytes((11, 22, 33))
    fake_fetch.pages[LINK] = ("image/png", payload)
    client.patch(f"/api/figures/{MIKU}", json={"image_url": LINK})
    lose()
    assert full(client).data == payload and thumbnail(client).size == (40, 60)


def test_a_lost_upload_shows_the_placeholder_and_is_not_forgotten(client):
    upload(client, png_bytes((44, 55, 66)))
    key = lose()
    assert full(client).mimetype == "image/svg+xml"
    assert client.get(f"/images/figures/{MIKU}/thumb").mimetype == "image/svg+xml"
    assert query("SELECT image_key FROM figures WHERE id=?", (MIKU,)) == [{"image_key": key}], "the file may come back from the backup"


def test_half_a_picture_does_not_break_the_grid(client):
    whole = picture_bytes("JPEG", (12, 34, 56), (400, 600))
    assert upload(client, whole[:len(whole) // 2], name="halb.jpg").status_code == 200
    assert client.get(f"/images/figures/{MIKU}/thumb").status_code == 200


# ---- Limits -------------------------------------------------------------------------------------

def test_a_file_may_be_as_large_as_the_limit_and_no_larger(client, monkeypatch):
    payload = png_bytes((7, 8, 9))
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(payload))
    assert upload(client, payload).status_code == 200
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(payload) - 1)
    answer = upload(client, payload, REM)
    assert answer.status_code == 400 and "15 MB" in answer.get_json()["error"]


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
@pytest.mark.parametrize("pixels", [
    pytest.param(2400 - 1, marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-16: Bilder bis zum Doppelten der Grenze von 60 Megapixeln werden angenommen, das Verkleinern braucht dann bis zu 1 GB Arbeitsspeicher")),
    2400 // 2 - 1,
])
def test_a_picture_with_too_many_pixels_is_refused(client, monkeypatch, pixels):
    monkeypatch.setattr(images, "MAX_PIXELS", pixels)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", pixels)
    assert upload(client, png_bytes((70, 80, 90), (40, 60))).status_code == 400


# ---- Thumbnails ---------------------------------------------------------------------------------

@pytest.mark.parametrize("size, expected", [((1000, 1500), (480, 720)), ((2000, 200), (480, 48)), ((300, 3000), (96, 960)), ((40, 60), (40, 60))])
def test_a_thumbnail_keeps_the_proportions_and_never_grows(client, size, expected):
    upload(client, png_bytes((size[0] % 255, 1, 2), size))
    assert thumbnail(client).size == expected


def test_a_photo_taken_sideways_is_upright(client):
    upload(client, photo(orientation=6), name="foto.jpg")
    picture = thumbnail(client).convert("RGB")
    assert picture.size == (200, 300)
    top, bottom = picture.getpixel((100, 40)), picture.getpixel((100, 260))
    assert top[2] > top[0] and bottom[0] > bottom[2], "turned to the right, not to the left"


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_transparent_stays_transparent(client, mode):
    if mode == "P":
        picture = Image.new("P", (40, 60), 1)
        picture.putpalette([0, 0, 0, 200, 30, 60])
        picture.paste(0, (0, 0, 40, 30))
    else:
        picture = Image.new("RGBA", (40, 60), (200, 30, 60, 255))
        picture.paste((0, 0, 0, 0), (0, 0, 40, 30))
        picture = picture.convert(mode)
    buffer = io.BytesIO()
    picture.save(buffer, "PNG", **({"transparency": 0} if mode == "P" else {}))
    upload(client, buffer.getvalue())
    small = thumbnail(client)
    assert small.mode == "RGBA"
    assert small.getpixel((20, 5))[3] < 20 and small.getpixel((20, 55))[3] > 235


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-17: fragen zwei Anfragen zugleich nach derselben neuen Vorschau, bekommt eine den Platzhalter")
def test_two_requests_for_a_new_thumbnail_both_get_it(client, monkeypatch):
    upload(client, png_bytes((101, 102, 103)))
    move, waiting = images.os.replace, [True]

    def meanwhile_another_request(source, target):
        if waiting:
            waiting.clear()
            assert client.get(f"/images/figures/{MIKU}/thumb").mimetype == "image/webp"
        move(source, target)
    monkeypatch.setattr(images.os, "replace", meanwhile_another_request)
    assert client.get(f"/images/figures/{MIKU}/thumb").mimetype == "image/webp"


# ---- While a picture is being fetched -----------------------------------------------------------

@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-18: solange beim Anlegen oder Ändern einer Figur ein Bild lädt, kann kein Konto etwas speichern (nach 10 s Fehler 500)")
@pytest.mark.parametrize("change", ["create", "update"])
def test_others_can_save_while_a_picture_loads(client, monkeypatch, change):
    saved = []

    def slow_download(url):
        other = sqlite3.connect(ophir_figures.config.DB_PATH, timeout=0)
        try:
            other.execute("INSERT INTO collection_entries(user_id,figure_id,created_at,updated_at) VALUES(2,?,'2026-01-01','2026-01-01')", (REM,))
            other.commit()
            saved.append(True)
        except sqlite3.OperationalError as error:
            saved.append(str(error))
        finally:
            other.close()
        raise images.ImageError("nicht geladen")
    monkeypatch.setattr(ophir_figures.figures, "download_image", slow_download)
    if change == "create":
        client.post("/api/figures", json={"name": "Neue Figur", "image_url": LINK})
    else:
        client.patch(f"/api/figures/{MIKU}", json={"image_url": LINK})
    assert saved == [True]


# ---- What a public profile gives away -----------------------------------------------------------

@pytest.fixture
def shared_photo(client, anonymous):
    upload(client, photo(), name="foto.jpg")
    client.post("/api/collection", json={"figure_id": MIKU})
    client.put("/api/account/public-profile", json={"slug": "sammlung", "enabled": True})
    return lambda size: anonymous.get(f"/u/sammlung/images/{MIKU}?size={size}")


def test_a_shared_photo_does_not_say_where_it_was_taken(shared_photo):
    answer = shared_photo("full")
    assert answer.status_code == 200
    assert places_and_camera(answer.data) == ({}, None)


def test_a_shared_photo_is_large_and_the_stored_original_stays_as_it_was(shared_photo, client):
    assert Image.open(io.BytesIO(shared_photo("full").data)).size == (300, 200), "a small photo is not blown up"
    assert full(client).data == photo(), "signed in, the original is still there"
    upload(client, photo(size=(3200, 2400)), name="foto.jpg")
    assert Image.open(io.BytesIO(shared_photo("full").data)).size == (1600, 1200)


def test_a_thumbnail_does_not_say_where_the_photo_was_taken(shared_photo, client):
    assert places_and_camera(photo())[1] == "Testkamera" and places_and_camera(photo())[0]
    assert places_and_camera(shared_photo("thumb").data) == ({}, None)
    assert places_and_camera(client.get(f"/images/figures/{MIKU}/thumb").data) == ({}, None)


# ---- What browsers keep -------------------------------------------------------------------------

def test_only_an_address_with_the_pictures_version_is_kept_for_good(client):
    version = upload(client, png_bytes()).get_json()["image_version"]
    for path in (f"/images/figures/{MIKU}", f"/images/figures/{MIKU}/thumb"):
        kept, plain, old = (client.get(f"{path}{query_string}").cache_control for query_string in (f"?v={version}", "", "?v=000000000000"))
        assert kept.immutable and kept.max_age == 31_536_000
        assert not plain.immutable and plain.max_age == 0 and not old.immutable and old.max_age == 0
