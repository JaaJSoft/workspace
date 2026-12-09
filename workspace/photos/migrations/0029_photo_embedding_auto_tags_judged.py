# The tables of tag thresholds as of this migration (EmbeddingBackend.
# tag_thresholds and video_tag_thresholds, by model key): what a file tagged
# before it was judged for. Copied here, a migration being a historical
# record that must not change with the live tables.

from django.db import migrations, models

_JUDGED = {
    "clip_vit_b32": (
        (
            "cake",
            "car",
            "cat",
            "christmas",
            "cocktail",
            "dog",
            "garden",
            "horse",
            "mountain",
            "snow",
            "sunset",
            "swimming pool",
            "wedding",
        ),
        (
            "cake",
            "cat",
            "cocktail",
            "dog",
            "garden",
            "horse",
            "mountain",
            "snow",
            "sunset",
        ),
    ),
    "siglip2_base": (
        (
            "beach",
            "bicycle",
            "boat",
            "cake",
            "car",
            "cat",
            "child",
            "christmas",
            "cocktail",
            "document",
            "dog",
            "forest",
            "garden",
            "horse",
            "lake",
            "mountain",
            "night",
            "screenshot",
            "sea",
            "skiing",
            "snow",
            "sunset",
            "swimming pool",
            "wedding",
        ),
        (
            "beach",
            "bicycle",
            "boat",
            "cake",
            "car",
            "cat",
            "christmas",
            "cocktail",
            "document",
            "dog",
            "forest",
            "garden",
            "horse",
            "mountain",
            "night",
            "sea",
            "skiing",
            "snow",
            "sunset",
            "swimming pool",
            "wedding",
        ),
    ),
    "jina_clip_v1": (
        (
            "airplane",
            "beach",
            "bicycle",
            "boat",
            "cake",
            "car",
            "cat",
            "cocktail",
            "document",
            "dog",
            "forest",
            "garden",
            "horse",
            "lake",
            "mountain",
            "screenshot",
            "selfie",
            "skiing",
            "snow",
            "sunset",
            "swimming pool",
            "wedding",
        ),
        (
            "airplane",
            "beach",
            "bicycle",
            "boat",
            "cake",
            "car",
            "cat",
            "cocktail",
            "document",
            "dog",
            "forest",
            "garden",
            "horse",
            "lake",
            "mountain",
            "selfie",
            "skiing",
            "snow",
            "sunset",
            "swimming pool",
            "wedding",
        ),
    ),
}


def record_judged_tags(apps, schema_editor):
    """Files tagged before are recorded as judged for the tags of their
    model's table then, and are judged for the tags it gained since."""
    PhotoEmbedding = apps.get_model("photos", "PhotoEmbedding")
    db = schema_editor.connection.alias
    tagged = PhotoEmbedding.objects.using(db).filter(auto_tagged_at__isnull=False)
    for model, (photo, video) in _JUDGED.items():
        tagged.filter(model=model, timestamp__isnull=True).update(
            auto_tags_judged=list(photo)
        )
        tagged.filter(model=model, timestamp__isnull=False).update(
            auto_tags_judged=list(video)
        )


class Migration(migrations.Migration):
    dependencies = [
        ("photos", "0028_remove_appearanceanalysis_appearance_count"),
    ]

    operations = [
        migrations.AddField(
            model_name="photoembedding",
            name="auto_tag_table",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="photoembedding",
            name="auto_tags_judged",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(record_judged_tags, migrations.RunPython.noop),
    ]
