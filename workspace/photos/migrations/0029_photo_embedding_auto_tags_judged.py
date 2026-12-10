"""The labels of the tags each model's tables held as of this migration
(EmbeddingBackend.tag_thresholds and video_tag_thresholds, keyed by text
then): what a file tagged before was judged for. Copied here, a migration
being a historical record that must not change with the live tables.
"""

from django.db import migrations, models

_JUDGED = {
    "clip_vit_b32": (
        (
            "Cake",
            "Car",
            "Cat",
            "Christmas",
            "Cocktail",
            "Dog",
            "Garden",
            "Horse",
            "Mountain",
            "Snow",
            "Sunset",
            "Swimming pool",
            "Wedding",
        ),
        (
            "Cake",
            "Cat",
            "Cocktail",
            "Dog",
            "Garden",
            "Horse",
            "Mountain",
            "Snow",
            "Sunset",
        ),
    ),
    "siglip2_base": (
        (
            "Beach",
            "Bicycle",
            "Boat",
            "Cake",
            "Car",
            "Cat",
            "Child",
            "Christmas",
            "Cocktail",
            "Document",
            "Dog",
            "Forest",
            "Garden",
            "Horse",
            "Lake",
            "Mountain",
            "Night",
            "Screenshot",
            "Sea",
            "Skiing",
            "Snow",
            "Sunset",
            "Swimming pool",
            "Wedding",
        ),
        (
            "Beach",
            "Bicycle",
            "Boat",
            "Cake",
            "Car",
            "Cat",
            "Christmas",
            "Cocktail",
            "Document",
            "Dog",
            "Forest",
            "Garden",
            "Horse",
            "Mountain",
            "Night",
            "Sea",
            "Skiing",
            "Snow",
            "Sunset",
            "Swimming pool",
            "Wedding",
        ),
    ),
    "jina_clip_v1": (
        (
            "Airplane",
            "Beach",
            "Bicycle",
            "Boat",
            "Cake",
            "Car",
            "Cat",
            "Cocktail",
            "Document",
            "Dog",
            "Forest",
            "Garden",
            "Horse",
            "Lake",
            "Mountain",
            "Screenshot",
            "Selfie",
            "Skiing",
            "Snow",
            "Sunset",
            "Swimming pool",
            "Wedding",
        ),
        (
            "Airplane",
            "Beach",
            "Bicycle",
            "Boat",
            "Cake",
            "Car",
            "Cat",
            "Cocktail",
            "Document",
            "Dog",
            "Forest",
            "Garden",
            "Horse",
            "Lake",
            "Mountain",
            "Selfie",
            "Skiing",
            "Snow",
            "Sunset",
            "Swimming pool",
            "Wedding",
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
