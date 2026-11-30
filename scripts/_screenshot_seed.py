"""Demo data and shot list for scripts/screenshots.py.

Everything here is deterministic (no faker, no randomness) so two runs
on the same UI produce visually identical captures. Dates are relative
to "now" so screenshots regenerated at release time always look
current.

Django models are imported inside functions: this module must stay
importable before ``django.setup()`` (``screenshots.py --list``).
"""

import io
import json
from datetime import timedelta
from pathlib import Path

AVATAR_SIZE = 256
AVATAR_COLORS = {
    "alex": (99, 102, 241),  # indigo
    "sam": (16, 185, 129),  # emerald
    "jordan": (245, 158, 11),  # amber
}


def _avatar_png(initials, color):
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (AVATAR_SIZE, AVATAR_SIZE), color)
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 96
        )
    except OSError:
        # Pillow's bundled scalable font: initials stay readable on a host
        # without DejaVu instead of shrinking to the tiny bitmap default.
        font = ImageFont.load_default(size=96)
    left, top, right, bottom = draw.textbbox((0, 0), initials, font=font)
    draw.text(
        (
            (AVATAR_SIZE - (right - left)) / 2 - left,
            (AVATAR_SIZE - (bottom - top)) / 2 - top,
        ),
        initials,
        fill="white",
        font=font,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _photo_png(start, end):
    """A diagonal two-tone gradient, standing in for a photograph.

    Flat fills read as placeholders in a thumbnail grid; a gradient gives
    the mosaic capture the texture a real photo library would have.
    """
    from PIL import Image

    vertical = Image.linear_gradient("L")
    diagonal = Image.blend(vertical, vertical.transpose(Image.Transpose.ROTATE_90), 0.5)
    img = Image.composite(
        Image.new("RGB", diagonal.size, end),
        Image.new("RGB", diagonal.size, start),
        diagonal,
    ).resize((800, 600), Image.Resampling.BICUBIC)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# The demo user's photo library: photos hand-picked from Open Images V7's
# validation set (Flickr photos licensed CC BY 2.0 by their authors), with
# when each was taken and the album it belongs to. The credits travel with the
# captures: screenshots.py writes them to docs/images/CREDITS.md.
LIBRARY_MANIFEST = Path(__file__).resolve().parent / "data" / "screenshot-photos.json"
LIBRARY_IMAGE_URL = "https://open-images-dataset.s3.amazonaws.com/validation/{}.jpg"
LIBRARY_LICENSE = "CC BY 2.0"
LIBRARY_LICENSE_URL = "https://creativecommons.org/licenses/by/2.0/"
# Big enough for the viewer at a 1280px viewport, a fraction of the originals.
LIBRARY_MAX_SIDE = 2048


def load_library():
    return json.loads(LIBRARY_MANIFEST.read_text(encoding="utf-8"))


# The People shots need someone seen again and again: one Flickr member's
# library from the face bench's dataset (scripts/photo_dataset.py), CC BY 2.0
# like the rest, in a folder of its own. Its photos keep their real dates, so
# they sit below the curated ones on the timeline.
PEOPLE_LIBRARY = "86665756@N00"
PEOPLE_FOLDER = "Friends"
# The demo contacts the largest face groups are named after, largest first;
# the next groups stay unnamed, as most of a real library's do.
PEOPLE_NAMES = ("Nina Berg", "Elena Fischer", "Priya Nair")


def load_people_library():
    from scripts import photo_dataset

    return photo_dataset.by_library(photo_dataset.load_manifest())[PEOPLE_LIBRARY]


def _library_jpegs(library, now):
    """{name: JPEG bytes} of every photo of *library*, carrying its capture
    date in EXIF the way a camera would: the timeline orders by it.

    The originals are downloaded once into the dataset cache and checked
    against the manifest's sha256, so every run captures the same pixels.
    """
    from PIL import Image, ImageOps

    from scripts import photo_dataset

    cache = photo_dataset.default_cache_dir().parent / "screenshot-photos"
    jpegs = {}
    for n, photo in enumerate(library):
        path = cache / f"{photo['id']}.jpg"
        photo_dataset._ensure(
            path, LIBRARY_IMAGE_URL.format(photo["id"]), photo["sha256"]
        )
        taken = (now - timedelta(days=photo["days_ago"])).replace(
            hour=photo["hour"], minute=(n * 7) % 60, second=0, microsecond=0
        )
        with Image.open(path) as original:
            img = ImageOps.exif_transpose(original).convert("RGB")
        img.thumbnail((LIBRARY_MAX_SIDE, LIBRARY_MAX_SIDE), Image.Resampling.LANCZOS)
        jpegs[photo["name"]] = _camera_jpeg(img, taken, photo["gps"])
    return jpegs


def _camera_jpeg(img, taken, gps=None):
    """*img* as a JPEG carrying EXIF the way a camera writes it: the capture
    date (with its UTC offset when *taken* is aware) and, given a
    ``(latitude, longitude)``, the GPS position the Map page places it at."""
    from fractions import Fraction

    from PIL import ExifTags, Image

    exif = Image.Exif()
    exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
    exif_ifd[ExifTags.Base.DateTimeOriginal] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if taken.tzinfo is not None:
        offset = taken.strftime("%z")  # +HHMM; EXIF writes it +HH:MM
        exif_ifd[ExifTags.Base.OffsetTimeOriginal] = f"{offset[:3]}:{offset[3:]}"
    if gps:
        gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
        for value, tag, ref_tag, refs in (
            (gps[0], ExifTags.GPS.GPSLatitude, ExifTags.GPS.GPSLatitudeRef, "NS"),
            (gps[1], ExifTags.GPS.GPSLongitude, ExifTags.GPS.GPSLongitudeRef, "EW"),
        ):
            # Degrees as one rational, minutes and seconds at zero: a valid
            # fix that keeps every decimal of the manifest's coordinate.
            gps_ifd[tag] = (Fraction(abs(value)).limit_denominator(10**6), 0, 0)
            gps_ifd[ref_tag] = refs[0] if value >= 0 else refs[1]
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, exif=exif)
    return buf.getvalue()


_MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
    b"trailer<</Size 4/Root 1 0 R>>\n%%EOF\n"
)


def _backdate(instance, ts):
    """Rewrite auto_now(_add) timestamps after creation."""
    fields = {}
    for name in ("created_at", "updated_at"):
        if hasattr(instance, name):
            fields[name] = ts
    type(instance).objects.filter(pk=instance.pk).update(**fields)


def seed(username, password):
    """Create the demo users and per-module data. Returns URL context."""
    from django.contrib.auth.models import Group, User
    from django.utils import timezone

    from workspace.core import setting_keys
    from workspace.core.changelog import get_latest_version
    from workspace.users.models import UserPresence
    from workspace.users.services.avatar import process_and_save_avatar
    from workspace.users.services.settings import set_setting

    now = timezone.localtime()

    users = {}
    for uname, first, last, initials in [
        (username, "Alex", "Martin", "AM"),
        ("sam", "Sam", "Rivera", "SR"),
        ("jordan", "Jordan", "Lee", "JL"),
    ]:
        user = User.objects.create_user(
            username=uname,
            email=f"{uname}@workspace.dev",
            first_name=first,
            last_name=last,
            password=password,
        )
        png = _avatar_png(initials, AVATAR_COLORS.get(uname, (99, 102, 241)))
        process_and_save_avatar(user, io.BytesIO(png), 0, 0, AVATAR_SIZE, AVATAR_SIZE)
        UserPresence.objects.get_or_create(user=user, defaults={"last_seen": now})
        # Neither the onboarding tour nor the "What's new" modal should
        # pop over the captures.
        set_setting(user, setting_keys.MODULE, setting_keys.ONBOARDING_COMPLETED, True)
        latest = get_latest_version()
        if latest:
            set_setting(
                user,
                setting_keys.MODULE,
                setting_keys.CHANGELOG_LAST_SEEN_VERSION,
                latest,
            )
        users[uname] = user

    alex, sam, jordan = users[username], users["sam"], users["jordan"]
    design_team = Group.objects.create(name="Design Team")
    for user in (alex, sam, jordan):
        user.groups.add(design_team)

    context = {}
    context["photos_uuid"], photos = _seed_files(alex, sam, design_team, now)
    context["album_uuid"] = _seed_albums(alex, design_team, photos)
    _seed_notes(alex, now, photos)
    context["conversation_uuid"], context["thread_uuid"] = _seed_chat(
        alex, sam, jordan, now
    )
    context["bot_conversation_uuid"] = _seed_ai(alex, now)
    context["poll_uuid"] = _seed_calendar(alex, sam, jordan, now)
    _seed_mail(alex, now)
    context["project_uuid"], context["task_uuid"] = _seed_projects(
        alex, sam, jordan, now
    )
    context["sprint_project_uuid"] = _seed_sprints(alex, sam, jordan, now)
    _seed_imports(alex, now)
    context["person_uuid"] = _seed_people(alex, sam, jordan, design_team)
    context["photo_person_uuid"] = _seed_photo_people(alex, context["photos_uuid"])
    _seed_notifications(alex, sam, jordan, now)
    context["vault_recovery_key"] = _seed_vault(alex)
    return context


def _seed_vault(alex):
    """Alex's two demo vaults, sealed and signed the way a browser does it.
    Returns the recovery key the unlock form asks for with the password."""
    from scripts.seed_vault import seed_vault_for

    return seed_vault_for(alex)["recovery_key"]


def _seed_files(alex, sam, group, now):
    from django.core.files.base import ContentFile

    from workspace.files.models import FileEvent, FileFavorite, FileTag, PinnedFolder
    from workspace.files.services import tree
    from workspace.photos.services.face_preferences import FACES_ENABLED
    from workspace.photos.services.preferences import MODULE as PHOTOS_MODULE
    from workspace.photos.services.preferences import SHOW_MAP
    from workspace.users.services.settings import set_setting

    # Tile size 2 (140px) instead of the 3 (180px) default: the mosaic
    # capture is 990px wide, so the smaller tiles fill it with two dense
    # rows instead of two sparse ones.
    set_setting(alex, "files", "preferences", {"mosaicTileSize": 2})

    def backdate_file(f, ts):
        _backdate(f, ts)
        type(f).objects.filter(pk=f.pk, last_event_at__isnull=False).update(
            last_event_at=ts
        )
        type(f).objects.filter(pk=f.pk, last_foreign_event_at__isnull=False).update(
            last_foreign_event_at=ts
        )
        FileEvent.objects.filter(file=f).update(created_at=ts)

    documents = tree.create_folder(alex, "Documents")
    photos = tree.create_folder(alex, "Photos", icon="image", color="text-warning")
    archive = tree.create_folder(alex, "Archive", icon="archive", color="text-neutral")

    csv = "month,revenue,expenses\nJanuary,12400,8100\nFebruary,13950,8420\nMarch,15200,9010\n"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<circle cx="32" cy="32" r="28" fill="#6366f1"/></svg>'
    )
    # The demo user's photo library lives in Photos: the Files mosaic shot
    # is taken there, and the Photos module shows the same pictures, on
    # tiles one step larger than the default so the shots show the photos.
    library = load_library()
    set_setting(alex, "photos", "tile_size", 4)
    # Face grouping and the map are opt-in per user (the instance turns them
    # on in screenshots.py): opted in before the uploads, every photo is read
    # the way an upload is.
    set_setting(alex, PHOTOS_MODULE, FACES_ENABLED, True)
    set_setting(alex, PHOTOS_MODULE, SHOW_MAP, True)
    jpegs = _library_jpegs(library, now)
    files = (
        [
            (documents, "Quarterly report.pdf", _MINIMAL_PDF, "application/pdf", 26),
            (documents, "budget-2026.csv", csv.encode(), "text/csv", 20),
            (
                None,
                "Roadmap.md",
                b"# Roadmap\n\n- Q3: mobile apps\n- Q4: offline mode\n",
                "text/markdown",
                8,
            ),
            (None, "logo.svg", svg.encode(), "image/svg+xml", 5),
        ]
        + [
            (
                photos,
                photo["name"],
                jpegs[photo["name"]],
                "image/jpeg",
                photo["days_ago"],
            )
            for photo in library
        ]
        + [
            # Copies kept "just in case": the Storage view ranks them as duplicates.
            (archive, f"backup-{name}", jpegs[name], "image/jpeg", 40)
            for name in ("glacier-lagoon.jpg", "forest-falls.jpg")
        ]
    )
    created = {}
    for parent, name, data, mime, days_ago in files:
        f = tree.create_file(
            alex, name, parent, content=ContentFile(data, name=name), mime_type=mime
        )
        backdate_file(f, now - timedelta(days=days_ago, hours=3))
        created[name] = f
    report = created["Quarterly report.pdf"]
    # The backups in Archive would show twice on the Photos timeline.
    from workspace.photos.services.hidden import hide_files

    hide_files(alex, [archive])

    FileFavorite.objects.create(owner=alex, file=report)
    FileFavorite.objects.create(owner=alex, file=photos)
    for name in ("quiraing.jpg", "pier.jpg", "ginger-cat.jpg"):
        FileFavorite.objects.create(owner=alex, file=created[name])
    PinnedFolder.objects.create(owner=alex, folder=photos, position=0)

    # Tags fill the list view's Tags column and the sidebar's pinned
    # tags; the same tags show up on notes, which are files too.
    tags = _seed_tags(
        alex,
        [
            ("client", "#3b82f6", True),
            ("2026", "#22c55e", False),
            ("draft", "#f97316", True),
        ],
    )
    for name, tag_names in [
        ("Quarterly report.pdf", ["client", "2026"]),
        ("budget-2026.csv", ["2026"]),
        ("Roadmap.md", ["draft"]),
        ("logo.svg", ["client"]),
        ("pier.jpg", ["client"]),
        ("white-beach.jpg", ["2026"]),
    ]:
        for tag_name in tag_names:
            FileTag.objects.create(file=created[name], tag=tags[tag_name])

    # Activity from another user, on a group drive the demo user can see:
    # the dashboard feed excludes the viewer's own actions.
    shared = tree.create_folder(sam, "Brand assets", group=group, icon="palette")
    for name, data, mime, hours_ago in [
        (
            "styleguide.md",
            b"# Styleguide\n\n## Colors\n- Indigo `#6366f1`\n",
            "text/markdown",
            26,
        ),
        ("banner.png", _photo_png((245, 158, 11), (249, 115, 22)), "image/png", 4),
    ]:
        f = tree.create_file(
            sam,
            name,
            shared,
            content=ContentFile(data, name=name),
            mime_type=mime,
            group=group,
        )
        backdate_file(f, now - timedelta(hours=hours_ago))

    return str(photos.uuid), {
        photo["name"]: created[photo["name"]] for photo in library
    }


def _seed_photo_people(alex, photos_uuid):
    """Import the people library under Photos, find its faces and name the
    largest groups after demo contacts. Returns the first one's contact."""
    from datetime import datetime

    from django.core.files.base import ContentFile
    from PIL import Image, ImageOps

    from scripts import photo_dataset
    from workspace.files.models import File
    from workspace.files.services import tree
    from workspace.people.models import Person
    from workspace.photos.queries import user_face_clusters
    from workspace.photos.services.face_analysis import analyze_faces, pending_faces_qs
    from workspace.photos.services.face_grouping import cluster_owner
    from workspace.photos.services.face_people import link_cluster

    library = load_people_library()
    paths = photo_dataset.fetch_images(library)
    folder = tree.create_folder(alex, PEOPLE_FOLDER, File.objects.get(pk=photos_uuid))
    for n, photo in enumerate(library, 1):
        with Image.open(paths[photo.photo_id]) as original:
            img = ImageOps.exif_transpose(original).convert("RGB")
        taken = datetime.fromisoformat(photo.taken)
        name = f"IMG_{n:04d}.jpg"
        data = _camera_jpeg(img, taken)
        tree.create_file(alex, name, folder, content=ContentFile(data, name=name))

    # Uploads queue their analysis; run whatever is still pending here, so
    # the grouping below sees every face whichever way the tasks ran.
    for file_obj in pending_faces_qs().filter(owner=alex):
        analyze_faces(file_obj)
    cluster_owner(alex.pk)

    clusters = user_face_clusters(alex).order_by("-photo_count", "created_at")
    named = []
    for cluster, display_name in zip(clusters, PEOPLE_NAMES, strict=False):
        person = Person.objects.get(owner=alex, display_name=display_name)
        link_cluster(cluster, person)
        named.append(person)
    return str(named[0].uuid)


def _seed_albums(alex, group, photos):
    """The albums of the library manifest, filled in its order. One is shared
    with the group, so the album shot shows its members. Returns that one."""
    from workspace.photos.services.album_sharing import share_album
    from workspace.photos.services.albums import create_album

    albums = {}
    for photo in load_library():
        if photo["album"]:
            albums.setdefault(photo["album"], []).append(photos[photo["name"]])
    created = {
        title: create_album(alex, title, files=files) for title, files in albums.items()
    }
    shared = created["Summer by the sea"]
    shared.cover = photos["pier.jpg"]
    shared.save(update_fields=["cover"])
    share_album(shared, role="viewer", acting_user=alex, group=group)
    return str(shared.uuid)


def _seed_tags(owner, specs):
    """Create (name, color, pinned) tags for *owner*; returns them by name."""
    from workspace.files.models import Tag

    return {
        name: Tag.objects.create(
            owner=owner, name=name, color=color, is_favorite=pinned
        )
        for name, color, pinned in specs
    }


def _seed_notes(alex, now, photos):
    """A few notes linked to one another, and to a photo, so the graph view
    has edges: each note only links to the ones written before it."""
    from django.core.files.base import ContentFile

    from workspace.files.models import File, FileTag
    from workspace.files.services import tree
    from workspace.files.services.links import refresh_file_links
    from workspace.notes.ui.views import _ensure_default_folders

    meeting = _seed_tags(alex, [("meeting", "#a855f7", True)])["meeting"]

    prefs, _ = _ensure_default_folders(alex)
    notes_folder = File.objects.get(uuid=prefs["defaultFolderUuid"])
    journal_folder = File.objects.get(uuid=prefs["journalFolderUuid"])
    created = {}

    def link(name):
        return f"[{name}](/notes?file={created[name].uuid})"

    pier = photos["pier.jpg"]
    notes = [
        (
            notes_folder,
            "Project kickoff",
            lambda: (
                "# Project kickoff\n\n## Goals\n\n- Ship the marketing site refresh\n"
                "- Migrate the blog\n- Improve Core Web Vitals\n\n"
                "## Open questions\n\n- Do we keep the old pricing page?\n"
            ),
            30,
        ),
        (
            notes_folder,
            "Reading list",
            lambda: (
                "# Reading list\n\n- [ ] Shape Up\n- [x] The Design of Everyday Things\n"
                "- [ ] Refactoring UI\n"
            ),
            52,
        ),
        (
            notes_folder,
            "Launch plan",
            lambda: (
                f"# Launch plan\n\nFollows the {link('Project kickoff')}.\n\n"
                "- Freeze copy on Thursday\n- Release on Friday morning\n\n"
                f"![pier.jpg](/api/v1/files/{pier.uuid}/content)\n"
            ),
            26,
        ),
        (
            notes_folder,
            "Design review notes",
            lambda: (
                f"# Design review notes\n\nAgreed on the deeper indigo for the hero. "
                f"Next steps are in the {link('Launch plan')}, goals in the "
                f"{link('Project kickoff')}.\n"
            ),
            20,
        ),
        (
            journal_folder,
            f"{now:%Y-%m-%d}",
            lambda: (
                f"# {now:%A, %B} {now.day}\n\nSketched the new hero section this morning, "
                f"then paired with Sam on the palette ({link('Design review notes')}). "
                f"Started a book from the {link('Reading list')}.\n"
            ),
            2,
        ),
    ]
    for parent, title, body, hours_ago in notes:
        name = f"{title}.md"
        f = tree.create_file(
            alex,
            name,
            parent,
            content=ContentFile(body().encode(), name=name),
            mime_type="text/markdown",
        )
        created[title] = f
        refresh_file_links(f)
        _backdate(f, now - timedelta(hours=hours_ago))
        if title == "Project kickoff":
            FileTag.objects.create(file=f, tag=meeting)


def _seed_chat(alex, sam, jordan, now):
    from workspace.chat.models import Conversation, ConversationMember, Message
    from workspace.chat.services.conversations import get_or_create_dm
    from workspace.chat.services.rendering import render_message_body
    from workspace.chat.services.threads import ensure_participants, recount_thread

    def post(conversation, author, body, ts, root=None):
        msg = Message.objects.create(
            conversation=conversation,
            author=author,
            body=body,
            body_html=render_message_body(body),
            thread_root=root,
            reply_to=root,
        )
        _backdate(msg, ts)
        return msg

    dm, _created = get_or_create_dm(alex, sam)
    post(dm, sam, "Did you see the new board? 👀", now - timedelta(hours=5))
    last = post(
        dm,
        alex,
        "Yes! Moving the launch tasks over now.",
        now - timedelta(hours=5, minutes=-4),
    )
    Conversation.objects.filter(pk=dm.pk).update(updated_at=last.created_at)

    group = Conversation.objects.create(
        kind=Conversation.Kind.GROUP,
        title="Design Team",
        created_by=alex,
    )
    ConversationMember.objects.bulk_create(
        ConversationMember(
            conversation=group,
            user=u,
            last_read_at=now,
            role=ConversationMember.Role.ADMIN
            if u == alex
            else ConversationMember.Role.MEMBER,
        )
        for u in (alex, sam, jordan)
    )
    thread = [
        (sam, "Morning! The new palette is live on the staging site 🎨", 130),
        (jordan, "Looks great. The contrast on the hero text is much better.", 121),
        (alex, "Agreed. Can we try the **indigo** variant for the buttons?", 104),
        (sam, "Sure, pushing it now - refresh in a minute.", 98),
        (jordan, "🚀", 95),
    ]
    posted = [
        post(group, author, body, now - timedelta(minutes=minutes_ago))
        for author, body, minutes_ago in thread
    ]
    Conversation.objects.filter(pk=group.pk).update(updated_at=posted[-1].created_at)

    # The buttons question grows a thread of its own, for the thread capture.
    root = posted[2]
    for author, body, minutes_ago in [
        (sam, "Deeper indigo or the lighter one from the styleguide?", 102),
        (alex, "The deeper one - it holds up better on the dark theme.", 101),
        (jordan, "Checked both themes on staging, contrast passes AA.", 97),
        (sam, "Done, it is live on the buttons too ✅", 96),
    ]:
        post(group, author, body, now - timedelta(minutes=minutes_ago), root=root)
    ensure_participants(root, [alex.pk, sam.pk, jordan.pk])
    recount_thread(root)
    return str(group.uuid), str(root.uuid)


def _seed_ai(alex, now):
    from django.contrib.auth.models import User

    from workspace.ai.models import BotProfile
    from workspace.chat.models import Conversation, Message
    from workspace.chat.services.conversations import get_or_create_dm
    from workspace.chat.services.rendering import render_message_body
    from workspace.users.services.avatar import process_and_save_avatar

    nova = User.objects.create_user(
        username="nova",
        email="nova@workspace.dev",
        first_name="Nova",
    )
    png = _avatar_png("N", (139, 92, 246))  # violet
    process_and_save_avatar(nova, io.BytesIO(png), 0, 0, AVATAR_SIZE, AVATAR_SIZE)
    BotProfile.objects.create(
        user=nova,
        is_public=True,
        description="General-purpose assistant for the whole workspace.",
        system_prompt="You are Nova, a helpful workspace assistant.",
    )

    dm, _created = get_or_create_dm(alex, nova)
    thread = [
        (alex, "Where does the website redesign stand? Give me a quick recap.", 47),
        (
            nova,
            "Here's where **Website Redesign** stands right now:\n\n"
            "- **In progress** - the new landing page hero (Sam) and the blog "
            "migration (Jordan)\n"
            "- **Up next** - the mobile navigation fix is *urgent* and due "
            "tomorrow\n"
            "- **Done** - the performance audit and the new color palette\n\n"
            "The board is on track for the release on Friday. 🚀",
            46,
        ),
        (alex, "Great. Draft a short announcement for the launch, please.", 43),
        (
            nova,
            "Here's a first draft:\n\n"
            "> Our website just got a fresh coat of paint 🎨 - a faster, "
            "cleaner site with a brand-new look, redesigned from the ground "
            "up. Take a look and tell us what you think!\n\n"
            "Want a longer version for the blog as well?",
            42,
        ),
    ]
    last = None
    for author, body, minutes_ago in thread:
        msg = Message.objects.create(
            conversation=dm,
            author=author,
            body=body,
            body_html=render_message_body(body),
        )
        last = now - timedelta(minutes=minutes_ago)
        _backdate(msg, last)
    Conversation.objects.filter(pk=dm.pk).update(updated_at=last)
    _seed_bot_panel(alex, nova, dm, now)
    return str(dm.uuid)


def _seed_bot_panel(alex, nova, dm, now):
    """What the bot conversation's info panel lists: a goal the bot works on
    by itself, a weekly message it sends, and what it remembers of Alex."""
    from datetime import time

    from workspace.ai.models import AgentGoal, ScheduledMessage, UserMemory

    AgentGoal.objects.create(
        conversation=dm,
        bot=nova,
        created_by=alex,
        title="Watch the launch metrics",
        goal="Follow the new site's Core Web Vitals and sign-ups after the "
        "launch, and tell me when something regresses.",
        success_criteria="Two weeks of stable metrics after the release.",
        reporting="Only when a metric drops by more than 10%.",
        deadline=now + timedelta(days=21),
        next_check_at=now + timedelta(hours=6),
        check_count=3,
        last_checked_at=now - timedelta(hours=18),
    )
    days_to_monday = (7 - now.weekday()) % 7 or 7
    ScheduledMessage.objects.create(
        conversation=dm,
        bot=nova,
        created_by=alex,
        prompt="Send me a recap of last week's project activity.",
        kind=ScheduledMessage.Kind.RECURRING,
        recurrence_unit=ScheduledMessage.RecurrenceUnit.WEEKS,
        recurrence_interval=1,
        recurrence_time=time(9, 0),
        recurrence_day=0,
        next_run_at=(now + timedelta(days=days_to_monday)).replace(
            hour=9, minute=0, second=0, microsecond=0
        ),
    )
    for key, content in [
        ("role", "Leads the website redesign with Sam and Jordan."),
        ("style", "Prefers short answers with bullet points."),
        ("timezone", "Works from Lyon, mornings are for deep work."),
    ]:
        UserMemory.objects.create(user=alex, bot=nova, key=key, content=content)


def _seed_calendar(alex, sam, jordan, now):
    from workspace.calendar.models import Calendar, Event, EventMember
    from workspace.calendar.services.recurrence_rule import apply_rule

    personal = Calendar.objects.create(name="Personal", color="primary", owner=alex)
    team = Calendar.objects.create(name="Team", color="secondary", owner=alex)

    today = now.replace(minute=0, second=0, microsecond=0)
    monday = today.replace(hour=0) - timedelta(days=today.weekday())
    # From Friday on, most of the week's meetings would already be behind
    # us and the agenda view would show nothing but the recurring yoga;
    # place them in the coming week instead.
    if today.weekday() >= 4:
        monday += timedelta(days=7)

    def event(cal, title, start, hours=1, rule="", **kwargs):
        ev = Event(
            calendar=cal,
            owner=alex,
            title=title,
            start=start,
            end=start + timedelta(hours=hours),
            **kwargs,
        )
        # apply_rule owns is_recurring/recurrence_until; setting them here
        # (or passing the rule to create()) would leave the row unexpandable.
        apply_rule(ev, rule)
        ev.save()
        return ev

    # Keep it later than "now" so the dashboard's upcoming widget shows
    # it, but inside working hours even when the script runs late.
    sprint_hour = min(max(now.hour + 1, 9), 20)
    sprint = event(
        team,
        "Sprint planning",
        today.replace(hour=sprint_hour),
        location="Meeting room 2",
    )
    event(personal, "Lunch with Sam", today.replace(hour=12, minute=30), 1)
    review = event(
        team,
        "Design review",
        monday + timedelta(days=2, hours=14),
        1,
        description="Walk through the new landing page",
    )
    event(team, "1:1 with Jordan", monday + timedelta(days=3, hours=11), 1)
    event(
        personal,
        "Yoga",
        monday.replace(hour=18),
        1,
        rule="RRULE:FREQ=WEEKLY",
    )
    release = monday + timedelta(days=4)
    Event.objects.create(
        calendar=team,
        owner=alex,
        title="Release day 🚀",
        start=release.replace(hour=0),
        end=release.replace(hour=0) + timedelta(days=1),
        all_day=True,
    )
    for ev, user, status in [
        (sprint, sam, EventMember.Status.ACCEPTED),
        (sprint, jordan, EventMember.Status.ACCEPTED),
        (review, sam, EventMember.Status.ACCEPTED),
        (review, jordan, EventMember.Status.PENDING),
    ]:
        EventMember.objects.create(event=ev, user=user, status=status)
    return _seed_poll(alex, sam, jordan, monday)


def _seed_poll(alex, sam, jordan, monday):
    """An open scheduling poll over next week's slots, voted on by the team
    and a guest who answered through the share link."""
    from workspace.calendar.models import Poll, PollInvitee, PollSlot, PollVote

    poll = Poll.objects.create(
        title="Team offsite",
        description="A day out of the office to plan the next quarter.",
        created_by=alex,
    )
    next_week = monday + timedelta(days=7)
    slots = [
        PollSlot.objects.create(
            poll=poll,
            start=next_week + timedelta(days=day, hours=9),
            end=next_week + timedelta(days=day, hours=17),
            position=n,
        )
        for n, day in enumerate((1, 2, 3))
    ]
    for user in (sam, jordan):
        PollInvitee.objects.create(poll=poll, user=user)
    Y, M, N = PollVote.Choice.YES, PollVote.Choice.MAYBE, PollVote.Choice.NO
    for voter, choices in [
        (alex, (Y, Y, M)),
        (sam, (Y, N, Y)),
        (jordan, (M, Y, Y)),
    ]:
        for slot, choice in zip(slots, choices, strict=True):
            PollVote.objects.create(slot=slot, user=voter, choice=choice)
    for slot, choice in zip(slots, (N, Y, Y), strict=True):
        PollVote.objects.create(
            slot=slot,
            guest_name="Morgan",
            voter_token="screenshot-guest-morgan",
            choice=choice,
        )
    return str(poll.uuid)


def _seed_mail(alex, now):
    from workspace.mail.models import MailAccount, MailFolder, MailMessage

    account = MailAccount.objects.create(
        owner=alex,
        email="alex@workspace.dev",
        username="alex@workspace.dev",
        imap_host="imap.workspace.dev",
        smtp_host="smtp.workspace.dev",
    )
    account.set_password("demo")
    account.save()

    folders = {}
    for name, display, ftype in [
        ("INBOX", "Inbox", MailFolder.FolderType.INBOX),
        ("Sent", "Sent", MailFolder.FolderType.SENT),
        ("Drafts", "Drafts", MailFolder.FolderType.DRAFTS),
        ("Archive", "Archive", MailFolder.FolderType.ARCHIVE),
        ("Trash", "Trash", MailFolder.FolderType.TRASH),
    ]:
        folders[name] = MailFolder.objects.create(
            account=account,
            name=name,
            display_name=display,
            folder_type=ftype,
        )

    inbox = folders["INBOX"]
    messages = [
        (
            "Sam Rivera",
            "sam@workspace.dev",
            "Palette variants for the hero",
            "I attached the two indigo variants we discussed - I prefer the deeper one.",
            2,
            False,
            True,
        ),
        (
            "Jordan Lee",
            "jordan@workspace.dev",
            "Re: Launch checklist",
            "DNS is done, staging is green. Remaining items are copy review and the 404 page.",
            5,
            False,
            False,
        ),
        (
            "GitHub",
            "notifications@github.com",
            "[workspace] Release v0.31.0 published",
            "Release v0.31.0 has been published. View the changelog for details.",
            9,
            True,
            False,
        ),
        (
            "Product Weekly",
            "digest@productweekly.dev",
            "Issue #142 - Onboarding that works",
            "This week: onboarding flows, pricing page teardowns, and a great case study.",
            26,
            True,
            False,
        ),
        (
            "Cloud Status",
            "status@cloudprovider.dev",
            "Maintenance window on Saturday",
            "Scheduled maintenance this Saturday 02:00-04:00 UTC. No downtime expected.",
            31,
            True,
            False,
        ),
        (
            "Sam Rivera",
            "sam@workspace.dev",
            "Offsite photos",
            "Uploaded the offsite photos to the shared drive - some really good ones!",
            50,
            True,
            False,
        ),
    ]
    for uid, (
        from_name,
        from_email,
        subject,
        body,
        hours_ago,
        is_read,
        starred,
    ) in enumerate(messages, start=1):
        MailMessage.objects.create(
            account=account,
            folder=inbox,
            imap_uid=uid,
            subject=subject,
            from_name=from_name,
            from_email=from_email,
            to_addresses=[{"name": alex.get_full_name(), "email": account.email}],
            date=now - timedelta(hours=hours_ago),
            snippet=body,
            body_text=body,
            body_html=f"<p>{body}</p>",
            is_read=is_read,
            is_starred=starred,
        )
    inbox.message_count = len(messages)
    inbox.unread_count = sum(1 for m in messages if not m[5])
    inbox.save(update_fields=["message_count", "unread_count"])


def _offset_date(now, days):
    return (now + timedelta(days=days)).date() if days is not None else None


def _seed_projects(alex, sam, jordan, now):
    from workspace.projects.models import (
        Epic,
        Label,
        Project,
        ProjectMember,
        Task,
        TaskComment,
        TaskEvent,
    )
    from workspace.projects.services.events import record_task_event
    from workspace.projects.services.projects import create_project
    from workspace.projects.services.tasks import create_task

    project = create_project(
        alex,
        name="Website Redesign",
        description="Q3 marketing site overhaul",
    )
    project.estimate_unit = Project.EstimateUnit.POINTS
    project.save(update_fields=["estimate_unit"])
    ProjectMember.objects.create(project=project, user=sam)
    ProjectMember.objects.create(project=project, user=jordan)

    statuses = {s.name: s for s in project.statuses.all()}
    labels = {
        name: Label.objects.create(project=project, name=name, color=color)
        for name, color in [
            ("Design", "primary"),
            ("Backend", "secondary"),
            ("Bug", "error"),
            ("Content", "accent"),
        ]
    }
    hero_description = (
        "Full-bleed hero with the new palette and a single, focused CTA.\n\n"
        "## Acceptance criteria\n\n"
        "- Headline and CTA follow the new styleguide\n"
        "- LCP stays under 2s on mobile\n"
        "- Light and dark theme variants\n"
    )
    epics = {
        name: Epic.objects.create(
            project=project,
            name=name,
            color=color,
            target_date=(now + timedelta(days=target_days)).date(),
        )
        for name, color, target_days in [
            ("Launch", "#6366f1", 12),
            ("Content refresh", "#06b6d4", 26),
        ]
    }

    # (title, status, priority, start, due, estimate, assignees, labels, epic,
    # created, completed) - start/due/created/completed are day offsets from
    # now. Start+due draws a bar on the timeline, a due date alone a marker;
    # created/completed spread the flow chart over the past weeks.
    def spec(
        title,
        status,
        priority,
        *,
        start=None,
        due=None,
        estimate=None,
        assignees=(),
        labels=(),
        epic=None,
        created,
        completed=None,
    ):
        """One task; start/due/created/completed are day offsets from now.

        Start+due draws a bar on the timeline, a due date alone a marker;
        created/completed spread the analytics flow chart over past weeks.
        """
        return locals()

    tasks = [
        spec(
            "Design new landing page hero",
            "In progress",
            "high",
            start=-4,
            due=3,
            estimate=5,
            assignees=[sam],
            labels=["Design"],
            epic="Launch",
            created=-18,
        ),
        spec(
            "Migrate blog articles",
            "In progress",
            "medium",
            start=-6,
            due=9,
            estimate=3,
            assignees=[jordan],
            labels=["Content"],
            epic="Content refresh",
            created=-12,
        ),
        spec(
            "Fix mobile navigation overlap",
            "To do",
            "urgent",
            due=1,
            estimate=2,
            assignees=[alex],
            labels=["Bug"],
            epic="Launch",
            created=-2,
        ),
        spec(
            "Set up newsletter signup API",
            "To do",
            "medium",
            start=2,
            due=8,
            estimate=3,
            assignees=[sam],
            labels=["Backend"],
            epic="Launch",
            created=-9,
        ),
        spec(
            "Write pricing page copy",
            "To do",
            "low",
            start=6,
            due=13,
            estimate=1,
            labels=["Content"],
            epic="Content refresh",
            created=-5,
        ),
        spec(
            "Audit current site performance",
            "Done",
            "medium",
            start=-20,
            due=-13,
            estimate=8,
            assignees=[alex],
            epic="Launch",
            created=-27,
            completed=-13,
        ),
        spec(
            "Pick a new color palette",
            "Done",
            "low",
            start=-15,
            due=-8,
            estimate=2,
            assignees=[sam],
            labels=["Design"],
            epic="Launch",
            created=-20,
            completed=-8,
        ),
        spec(
            "Dark mode support",
            "Backlog",
            "low",
            estimate=5,
            labels=["Design"],
            created=-33,
        ),
        spec(
            "Customer testimonials section",
            "Backlog",
            "medium",
            labels=["Content"],
            epic="Content refresh",
            created=-40,
        ),
    ]
    hero = None
    for t in tasks:
        title, assignees = t["title"], t["assignees"]
        task = create_task(
            project,
            alex,
            title=title,
            description=hero_description if title.startswith("Design new") else "",
            status=statuses[t["status"]],
            priority=t["priority"],
            start_date=_offset_date(now, t["start"]),
            due_date=_offset_date(now, t["due"]),
            estimate=t["estimate"],
            assignees=assignees,
            labels=[labels[name] for name in t["labels"]],
            epic=epics[t["epic"]] if t["epic"] else None,
        )
        if hero is None:
            hero = task
        created_at = now + timedelta(days=t["created"], hours=-2)
        _backdate(task, created_at)
        task.events.filter(type=TaskEvent.Type.CREATED).update(created_at=created_at)
        if t["completed"] is not None:
            # The move onto the board is what cycle time is measured from.
            started_at = now + timedelta(days=t["start"], hours=-1)
            moved_event = record_task_event(
                task,
                type=TaskEvent.Type.MOVED,
                actor=assignees[0] if assignees else alex,
                from_status=statuses["To do"],
                to_status=statuses["In progress"],
            )
            _backdate(moved_event, started_at)
            completed_at = now + timedelta(days=t["completed"], hours=-1)
            Task.objects.filter(pk=task.pk).update(completed_at=completed_at)
            done_event = record_task_event(
                task,
                type=TaskEvent.Type.COMPLETED,
                actor=assignees[0] if assignees else alex,
                from_status=statuses["In progress"],
                to_status=statuses["Done"],
            )
            _backdate(done_event, completed_at)

    # Comment thread for the task-panel capture.
    for author, body, hours_ago in [
        (sam, "First iteration is on staging - used the deeper indigo.", 6),
        (jordan, "Looks sharp. Can we A/B the headline before launch?", 3),
    ]:
        comment = TaskComment.objects.create(task=hero, author=author, body=body)
        _backdate(comment, now - timedelta(hours=hours_ago))

    return str(project.uuid), str(hero.uuid)


def _seed_sprints(alex, sam, jordan, now):
    """A second, scrum project: one closed sprint, the running one the sprint
    board capture shows, and the next one planned from the backlog.

    The sprints are written as rows rather than walked through start and
    complete: the capture only needs their state, and the services would
    stamp today's dates on what the seed backdates.
    """
    from workspace.projects.models import Project, ProjectMember, Sprint, Task
    from workspace.projects.services.projects import create_project
    from workspace.projects.services.tasks import create_task

    project = create_project(
        alex,
        name="Mobile App",
        description="iOS and Android companion app",
        project_type=Project.Type.SCRUM,
    )
    project.estimate_unit = Project.EstimateUnit.POINTS
    project.save(update_fields=["estimate_unit"])
    for user in (sam, jordan):
        ProjectMember.objects.create(project=project, user=user)
    statuses = {s.name: s for s in project.statuses.all()}
    today = now.date()

    def sprint(name, state, start, end, goal=""):
        return Sprint.objects.create(
            project=project,
            name=name,
            goal=goal,
            state=state,
            start_date=today + timedelta(days=start),
            end_date=today + timedelta(days=end),
            closed_at=(now + timedelta(days=end))
            if state == Sprint.State.CLOSED
            else None,
        )

    closed = sprint("Sprint 1", Sprint.State.CLOSED, -21, -8)
    active = sprint(
        "Sprint 2", Sprint.State.ACTIVE, -7, 6, goal="Sign-in and offline sync"
    )
    planned = sprint("Sprint 3", Sprint.State.PLANNED, 7, 20)

    # (title, sprint, status, priority, estimate, assignee)
    for title, in_sprint, status, priority, estimate, assignee in [
        ("Set up the app shell", closed, "Done", "high", 5, alex),
        ("Design the onboarding screens", closed, "Done", "medium", 3, sam),
        ("Sign in with the workspace account", active, "Done", "high", 5, jordan),
        ("Offline cache for files", active, "In progress", "high", 8, alex),
        ("Push notifications on Android", active, "In progress", "medium", 5, jordan),
        ("Photo upload from the camera roll", active, "To do", "medium", 3, sam),
        ("Dark theme", active, "To do", "low", 2, None),
        ("Share sheet extension", planned, "Backlog", "medium", 5, None),
        ("Biometric unlock", planned, "Backlog", "low", 3, None),
    ]:
        task = create_task(
            project,
            alex,
            title=title,
            status=statuses[status],
            priority=priority,
            estimate=estimate,
            assignees=[assignee] if assignee else [],
            sprint=in_sprint,
        )
        if status == "Done":
            Task.objects.filter(pk=task.pk).update(
                completed_at=now
                + timedelta(days=-9 if in_sprint is closed else -2, hours=-3)
            )
    return str(project.uuid)


def _seed_imports(alex, now):
    """A Nextcloud connection with a finished import, and a WebDAV one still
    copying. The page only reads these rows: no remote is ever contacted."""
    from workspace.imports.models import ImportConnection, ImportJob, ImportJobItem

    def job(connection, status, kinds, options, stats, started, finished=None):
        row = ImportJob.objects.create(
            connection=connection,
            kinds=kinds,
            options=options,
            status=status,
            stats=stats,
            started_at=now - started,
            finished_at=(now - finished) if finished else None,
            heartbeat_at=now if status == ImportJob.Status.RUNNING else None,
        )
        _backdate(row, now - started)
        return row

    nextcloud = ImportConnection.objects.create(
        owner=alex,
        provider="nextcloud",
        name="My old Nextcloud",
        base_url="https://cloud.example.org",
        username="alex",
        capabilities={
            "server_version": "30.0.4",
            "quota_used": 18_400_000_000,
            "quota_available": 81_600_000_000,
        },
        last_checked_at=now - timedelta(days=2),
    )
    done = job(
        nextcloud,
        ImportJob.Status.COMPLETED,
        ["files", "contacts"],
        {
            "files": {"source_path": "/", "on_conflict": "rename"},
            "contacts": {"books": [{"remote_id": "/contacts", "group": None}]},
        },
        {
            "files": {
                "phase": "done",
                "total_files": 2_412,
                "files": 2_409,
                "failed": 3,
                "bytes": 17_900_000_000,
            },
            "contacts": {
                "phase": "done",
                "total_cards": 184,
                "cards": 184,
                "created": 176,
                "updated": 8,
                "lists": 4,
            },
        },
        started=timedelta(days=2, hours=3),
        finished=timedelta(days=2),
    )
    for name in ("Videos/2019-wedding.mov", "Photos/IMG_0044.HEIC", "Shared/.lock"):
        ImportJobItem.objects.create(
            job=done,
            kind="files",
            remote_id=f"/{name}",
            status=ImportJobItem.Status.FAILED,
            error="The server closed the connection.",
        )

    webdav = ImportConnection.objects.create(
        owner=alex,
        provider="webdav",
        name="NAS at home",
        base_url="https://nas.example.org/remote.php/dav/files/alex/Archive",
        username="alex",
        last_checked_at=now - timedelta(minutes=20),
    )
    job(
        webdav,
        ImportJob.Status.RUNNING,
        ["files"],
        {"files": {"source_path": "/", "on_conflict": "rename"}},
        {
            "files": {
                "phase": "copying",
                "planned": True,
                "total_files": 5_830,
                "files": 3_214,
                "unchanged": 120,
                "bytes": 9_200_000_000,
            }
        },
        started=timedelta(minutes=18),
    )


def _seed_people(alex, sam, jordan, group):
    from datetime import date

    from workspace.people.services.avatar import save_avatar
    from workspace.people.services.lists import add_members, create_list
    from workspace.people.services.persons import create_person

    def contact(scope, given, family, organization="", title="", **fields):
        return create_person(
            **scope,
            display_name=f"{given} {family}",
            given_name=given,
            family_name=family,
            organization=organization,
            title=title,
            **fields,
        )

    mine = {"owner": alex}
    # The capture opens this one: enough on the card to fill every section
    # of the panel (several emails and phones, an address, a list, notes).
    camille = contact(
        mine,
        "Camille",
        "Roux",
        "Atelier Nord",
        "Art director",
        birthday=date(1988, 4, 12),
        emails=[
            {"value": "camille@ateliernord.fr", "type": "work"},
            {"value": "camille.roux@gmail.com", "type": "home"},
        ],
        phones=[
            {"value": "+33 6 12 34 56 78", "type": "cell"},
            {"value": "+33 4 72 00 12 34", "type": "work"},
        ],
        addresses=[
            {
                "street": "12 rue des Lilas",
                "city": "Lyon",
                "region": "",
                "postal_code": "69003",
                "country": "France",
                "type": "work",
            }
        ],
        notes="Met at the Lyon design meetup. Prefers a call over email for "
        "anything urgent.",
    )
    png = _avatar_png("CR", (244, 63, 94))  # rose
    save_avatar(camille, io.BytesIO(png), 0, 0, AVATAR_SIZE, AVATAR_SIZE)

    priya = contact(
        mine,
        "Priya",
        "Nair",
        "Bright Labs",
        "Product manager",
        emails=[{"value": "priya@brightlabs.io", "type": "work"}],
        phones=[{"value": "+44 20 7946 0123", "type": "work"}],
    )
    elena = contact(
        mine,
        "Elena",
        "Fischer",
        "Fischer & Co",
        "Accountant",
        emails=[{"value": "elena@fischer-co.de", "type": "work"}],
    )
    contact(
        mine,
        "Marco",
        "Bianchi",
        title="Photographer",
        emails=[{"value": "hello@marcobianchi.photo", "type": "work"}],
        phones=[{"value": "+39 333 123 4567", "type": "cell"}],
    )
    contact(
        mine,
        "Tom",
        "Okafor",
        emails=[{"value": "tom.okafor@gmail.com", "type": "home"}],
        phones=[{"value": "+1 415 555 0134", "type": "cell"}],
    )
    contact(
        mine,
        "Nina",
        "Berg",
        emails=[{"value": "nina.berg@icloud.com", "type": "home"}],
    )
    # Linked contacts show the account's own avatar and name.
    for user in (sam, jordan):
        contact(
            mine,
            user.first_name,
            user.last_name,
            emails=[{"value": user.email, "type": "work"}],
            linked_user=user,
        )
    clients = create_list(owner=alex, name="Clients")
    add_members(clients, [camille, priya, elena])

    # A group only earns its sidebar row once it holds a contact.
    shared = {"group": group}
    lucas = contact(
        shared,
        "Lucas",
        "Moreau",
        "Printworks",
        "Account manager",
        emails=[{"value": "lucas@printworks.fr", "type": "work"}],
        phones=[{"value": "+33 1 44 55 66 77", "type": "work"}],
    )
    aiko = contact(
        shared,
        "Aiko",
        "Tanaka",
        "Glyph Foundry",
        "Type designer",
        emails=[{"value": "aiko@glyphfoundry.jp", "type": "work"}],
    )
    vendors = create_list(group=group, name="Vendors")
    add_members(vendors, [lucas, aiko])
    return str(camille.uuid)


def _seed_notifications(alex, sam, jordan, now):
    # Rows are created directly instead of going through notify(): the
    # service also queues a Celery push task and publishes SSE, neither of
    # which exists in the throwaway environment. Icons still come from the
    # module registry so they match what notify() would produce.
    from workspace.core.module_registry import registry
    from workspace.notifications.models import Notification

    entries = [
        (
            "chat",
            sam,
            "Sam Rivera mentioned you in Design Team",
            "Agreed. Can we try the indigo variant for the buttons?",
            "/chat",
            "normal",
            None,
            timedelta(minutes=25),
        ),
        (
            "calendar",
            jordan,
            "Invitation: Design review",
            "Wednesday 14:00 · Walk through the new landing page",
            "/calendar",
            "normal",
            None,
            timedelta(hours=2),
        ),
        (
            "projects",
            sam,
            "Sam Rivera assigned you WR-3",
            "Fix mobile navigation overlap - due tomorrow",
            "/projects",
            "high",
            None,
            timedelta(hours=4),
        ),
        (
            "files",
            sam,
            "Sam Rivera shared Brand assets with you",
            "2 files · styleguide.md, banner.png",
            "/files",
            "normal",
            now - timedelta(hours=20),
            timedelta(days=1),
        ),
    ]
    for origin, actor, title, body, url, priority, read_at, age in entries:
        module = registry.get(origin)
        notif = Notification.objects.create(
            recipient=alex,
            origin=origin,
            icon=module.icon if module else "bell",
            title=title,
            body=body,
            url=url,
            actor=actor,
            priority=priority,
            read_at=read_at,
        )
        _backdate(notif, now - age)


# ---------------------------------------------------------------------------
# Shot list - name matches the file in docs/images/, path is formatted with
# the context returned by seed(). "prep" runs on the loaded page before the
# capture (switch views, open panels, ...).
# ---------------------------------------------------------------------------


def _files_view(mode):
    # Dispatch the click from JS: the drawer layout overlaps the toggle
    # enough that Playwright's hit-testing refuses a trusted click. The
    # choice persists per user, so each files shot sets its own view.
    def prep(page):
        page.evaluate(f"document.querySelector('[title=\"{mode} view\"]').click()")
        # Park the cursor: whatever sits under the viewport centre would
        # otherwise be captured hovered (selection ring, row menu).
        page.mouse.move(5, 5)
        page.wait_for_timeout(600)
        # Thumbnails are lazy images fetched one request each; on a slow
        # host the fixed settle leaves half the grid still grey.
        page.wait_for_function(
            "[...document.images].every(img => img.complete && img.naturalWidth > 0)",
            timeout=15000,
        )

    return prep


def _photos_loaded(page):
    # Park the cursor first: a hovered tile starts its preview. Tiles are lazy
    # images, and those below the fold never load: wait for the ones on screen.
    # A closed dialog's image (the People merge dialog's) is laid out, hidden
    # and empty: it never loads either.
    page.mouse.move(5, 5)
    page.wait_for_function(
        """[...document.images]
               .filter(img => {
                   const r = img.getBoundingClientRect();
                   return r.width && r.bottom > 0 && r.top < innerHeight
                       && img.getAttribute('src')
                       && img.checkVisibility({ visibilityProperty: true, opacityProperty: true });
               })
               .every(img => img.complete && img.naturalWidth > 0)""",
        timeout=15000,
    )
    page.wait_for_timeout(500)


def _map_loaded(page):
    # The map fits the library once its positions arrive; wait for every
    # tile and every group's thumbnail on screen, then for the grid beside it.
    page.mouse.move(5, 5)
    page.wait_for_function(
        """document.querySelectorAll('.leaflet-marker-icon').length > 0
               && [...document.querySelectorAll('.leaflet-tile')]
                      .every(img => img.complete)""",
        timeout=20000,
    )
    _photos_loaded(page)


def _photo_properties(name):
    # The viewer over the timeline, its properties panel open: the photo's
    # details and its position on the small map.
    def prep(page):
        _photos_loaded(page)
        page.click(f'button[title="{name}"]')
        page.click('button[title^="Properties"]')
        page.mouse.move(5, 5)
        page.wait_for_function(
            """[...document.querySelectorAll('.leaflet-tile')]
                   .some(img => img.complete && img.naturalWidth > 0)""",
            timeout=20000,
        )
        page.wait_for_timeout(1000)

    return prep


def _storage_view(page):
    # The dialog opens from ?storage=; its chart and lists load after it.
    page.wait_for_selector("text=Largest files", timeout=15000)
    page.mouse.move(5, 5)
    page.wait_for_timeout(1500)


def _notes_graph(page):
    # The force layout keeps moving for a few seconds after the data lands.
    canvas = page.wait_for_selector("canvas", timeout=15000)
    page.wait_for_timeout(3000)
    # A handful of notes settles small in the middle of the canvas: zoom in.
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, -400)
    page.mouse.move(5, 5)
    page.wait_for_timeout(1500)


def _contact_photos(page):
    # The Photos section sits below the contact's cards: bring it in view.
    _person_panel(page)
    page.locator("text=See all").first.scroll_into_view_if_needed()
    _photos_loaded(page)


def _compose_suggestions(page):
    page.click('button[title="Compose (C)"]')
    to = page.locator('input[x-model="_tagInput.to"]')
    to.wait_for(state="visible")
    to.press_sequentially("am", delay=120)
    page.wait_for_timeout(1500)


def _bot_info_panel(page):
    page.click('button[title^="Conversation info"]')
    goal = page.locator("text=Watch the launch metrics").first
    goal.wait_for(timeout=15000)
    # The bot's own sections sit below the members and shared media.
    goal.scroll_into_view_if_needed()
    page.mouse.move(5, 5)
    page.wait_for_timeout(1000)


def _unlocked_vault(page, vault_recovery_key):
    # The keys live in the page only: unlock and open the entry without
    # navigating, or the vault locks again. Argon2id takes a few seconds.
    from scripts.seed_vault import MASTER_PASSWORD

    page.fill("input[autocomplete='current-password']", MASTER_PASSWORD)
    page.fill("input[aria-label='Recovery key']", vault_recovery_key)
    page.click("button:has-text('Unlock')")
    page.wait_for_function(
        "() => window.vaultSession && window.vaultSession.isUnlocked()",
        timeout=60000,
    )
    page.click("tbody tr:has-text('GitHub')")
    page.mouse.move(5, 5)
    page.wait_for_timeout(1500)


def _calendar_agenda(page):
    # Several responsive variants of the switcher exist; click the
    # visible one (offsetParent is null for hidden elements).
    page.evaluate(
        """[...document.querySelectorAll('button')]
               .find(b => b.offsetParent && b.textContent.trim() === 'Agenda')
               ?.click()"""
    )
    # Park the cursor so no event hover-popover sneaks into the capture.
    page.mouse.move(5, 5)
    page.wait_for_timeout(1000)


def _open_first_mail(page):
    page.click("text=Palette variants for the hero")
    page.wait_for_timeout(1500)
    # Opening marks the message read, which the demo account's mail server
    # (there is none) refuses: drop the warning toast it raises.
    page.evaluate("window.AppAlert?.clearAll()")


def _open_first_note(page):
    page.click("text=Project kickoff")
    page.wait_for_timeout(1500)


def _person_panel(page):
    # The panel is fetched after load; wait for the name field to carry
    # the contact rather than trusting the fixed settle.
    page.wait_for_function(
        "document.querySelector('#person-panel input[placeholder=\"Name\"]')?.value",
        timeout=15000,
    )
    # Park the cursor so no row or field is captured hovered.
    page.mouse.move(5, 5)
    page.wait_for_timeout(500)


def _open_notifications(page):
    page.click('button[title="Notifications"]')
    # Park the cursor so no list item is captured hovered.
    page.mouse.move(5, 5)
    page.wait_for_timeout(1500)


SHOTS = [
    {"name": "home", "path": "/"},
    {
        "name": "files_1",
        "path": "/files/{photos_uuid}",
        "prep": _files_view("Mosaic"),
    },
    {"name": "files_2", "path": "/files", "prep": _files_view("List")},
    {"name": "files_3", "path": "/files?storage=root", "prep": _storage_view},
    {"name": "photos_1", "path": "/photos", "prep": _photos_loaded},
    {"name": "photos_2", "path": "/photos/albums/{album_uuid}", "prep": _photos_loaded},
    # Over Europe rather than the whole library: the world view is mostly
    # sea, and a closer one shows the map the photos sit on.
    {"name": "photos_3", "path": "/photos/map?lat=56&lng=-4&z=4", "prep": _map_loaded},
    {"name": "photos_4", "path": "/photos/people", "prep": _photos_loaded},
    {"name": "photos_5", "path": "/photos/people/review", "prep": _photos_loaded},
    {"name": "photos_6", "path": "/photos", "prep": _photo_properties("quiraing.jpg")},
    {"name": "chat_1", "path": "/chat/{conversation_uuid}"},
    {"name": "chat_2", "path": "/chat/{conversation_uuid}?thread={thread_uuid}"},
    {"name": "calendar_1", "path": "/calendar", "settle_ms": 3000},
    {
        "name": "calendar_2",
        "path": "/calendar",
        "settle_ms": 3000,
        "prep": _calendar_agenda,
    },
    {"name": "calendar_3", "path": "/calendar?poll={poll_uuid}", "settle_ms": 3000},
    {"name": "mail_1", "path": "/mail", "prep": _open_first_mail},
    {"name": "mail_2", "path": "/mail", "prep": _compose_suggestions},
    {"name": "notes_1", "path": "/notes", "prep": _open_first_note},
    {"name": "notes_2", "path": "/notes?view=graph", "prep": _notes_graph},
    {"name": "projects_1", "path": "/projects/{project_uuid}/board"},
    {
        "name": "projects_2",
        "path": "/projects/{project_uuid}/board?task={task_uuid}",
        "settle_ms": 2500,
    },
    {
        "name": "projects_3",
        "path": "/projects/{project_uuid}/timeline?scale=month",
        "settle_ms": 2500,
    },
    {"name": "projects_4", "path": "/projects/{project_uuid}/analytics"},
    {"name": "projects_5", "path": "/projects/{sprint_project_uuid}/board"},
    {"name": "ai_1", "path": "/chat/{bot_conversation_uuid}"},
    {"name": "ai_2", "path": "/chat/{bot_conversation_uuid}", "prep": _bot_info_panel},
    {
        "name": "people_1",
        "path": "/people?person={person_uuid}",
        "prep": _person_panel,
    },
    {
        "name": "people_2",
        "path": "/people?person={photo_person_uuid}",
        "prep": _contact_photos,
    },
    {"name": "imports_1", "path": "/imports"},
    {
        "name": "vault_1",
        "path": "/vault",
        "prep": _unlocked_vault,
        "prep_context": ["vault_recovery_key"],
    },
    {"name": "notifications_1", "path": "/", "prep": _open_notifications},
    # The same pages under the dark theme, for the README's banner and its
    # light-and-dark pairs. Kept last: the theme is switched once for all.
    {"name": "home_dark", "path": "/", "theme": "dark"},
    {"name": "photos_dark", "path": "/photos", "prep": _photos_loaded, "theme": "dark"},
    {"name": "chat_dark", "path": "/chat/{conversation_uuid}", "theme": "dark"},
    {
        "name": "projects_dark",
        "path": "/projects/{project_uuid}/board",
        "theme": "dark",
    },
    {"name": "mail_dark", "path": "/mail", "prep": _open_first_mail, "theme": "dark"},
]
