"""The tags every library is tagged with, whatever tags its owner made.

Each is an Open Images label, so the embedding bench (scripts/embedding_bench.py)
measures it on photos people verified, and calibrates the threshold it is
placed under (``EmbeddingBackend.tag_max_distance``). The tag is created
with its icon, under its name in its owner's language, and a photo matched
against the English name in lower case: the vectors are of English text.

Plain data, importing nothing: the bench loads this file by its path, outside
Django.
"""

from __future__ import annotations

from typing import NamedTuple


def gettext_noop(message):
    """Django's marker, defined here: makemessages extracts the names it
    wraps whatever it is bound to, and auto_tags translates them."""
    return message


class ClassicTag(NamedTuple):
    # The Open Images display name the bench scores it against.
    label: str
    # In English; auto_tags translates it for the tag it creates.
    name: str
    # The Lucide icon the tag is created with; its owner can change it.
    icon: str = "tag"
    # Other labels that mean the tag is right: Open Images splits a broad
    # thing across narrower labels (a plate of food is often only Dish or
    # Cuisine), and the bench would count each as a mistake.
    also: tuple[str, ...] = ()

    @property
    def text(self):
        """What a photo's vector is compared to, in English whatever the
        owner's language."""
        return self.name.lower()


CLASSIC_TAGS = (
    ClassicTag("Dog", gettext_noop("Dog"), "dog", ("Dog breed", "Street dog")),
    ClassicTag("Cat", gettext_noop("Cat"), "cat"),
    ClassicTag("Bird", gettext_noop("Bird"), "bird", ("Seabird", "Shorebird")),
    ClassicTag("Horse", gettext_noop("Horse"), "paw-print"),
    ClassicTag("Beach", gettext_noop("Beach"), "tree-palm"),
    ClassicTag("Mountain", gettext_noop("Mountain"), "mountain", ("Mountain range",)),
    ClassicTag("Snow", gettext_noop("Snow"), "snowflake"),
    ClassicTag("Sea", gettext_noop("Sea"), "waves", ("Ocean",)),
    ClassicTag(
        "Forest", gettext_noop("Forest"), "trees", ("Woodland", "Jungle", "Rainforest")
    ),
    ClassicTag("Lake", gettext_noop("Lake"), "fish", ("Loch", "Reservoir")),
    ClassicTag("Sunset", gettext_noop("Sunset"), "sunset", ("Dusk",)),
    ClassicTag(
        "Flower",
        gettext_noop("Flowers"),
        "flower-2",
        ("Wildflower", "Bouquet", "Cut flowers", "Garden roses", "Flower Arranging"),
    ),
    ClassicTag("Garden", gettext_noop("Garden"), "sprout"),
    ClassicTag(
        "City",
        gettext_noop("City"),
        "building-2",
        (
            "Metropolitan area",
            "Downtown",
            "Urban area",
            "Skyscraper",
            "Cityscape",
            "Skyline",
        ),
    ),
    ClassicTag("Night", gettext_noop("Night"), "moon-star", ("Midnight",)),
    ClassicTag("Car", gettext_noop("Car"), "car"),
    ClassicTag("Boat", gettext_noop("Boat"), "sailboat"),
    ClassicTag("Airplane", gettext_noop("Airplane"), "plane"),
    ClassicTag("Bicycle", gettext_noop("Bicycle"), "bike"),
    ClassicTag(
        "Meal",
        gettext_noop("Meal"),
        "utensils",
        ("Lunch", "Dinner", "Brunch", "Breakfast"),
    ),
    ClassicTag("Cake", gettext_noop("Cake"), "cake-slice", ("Birthday cake",)),
    ClassicTag("Cocktail", gettext_noop("Cocktail"), "martini"),
    ClassicTag("Baby", gettext_noop("Baby"), "baby"),
    ClassicTag("Child", gettext_noop("Child"), "toy-brick"),
    ClassicTag("Selfie", gettext_noop("Selfie"), "scan-face"),
    ClassicTag("Wedding", gettext_noop("Wedding"), "gem", ("Bride",)),
    ClassicTag("Birthday", gettext_noop("Birthday"), "cake", ("Birthday cake",)),
    ClassicTag("Party", gettext_noop("Party"), "party-popper"),
    ClassicTag(
        "Christmas",
        gettext_noop("Christmas"),
        "tree-pine",
        ("Christmas decoration", "Christmas tree"),
    ),
    ClassicTag("Skiing", gettext_noop("Skiing"), "cable-car"),
    ClassicTag("Swimming pool", gettext_noop("Swimming pool"), "waves-ladder"),
    ClassicTag("Screenshot", gettext_noop("Screenshot"), "monitor-smartphone"),
    ClassicTag("Document", gettext_noop("Document"), "file-text"),
    ClassicTag(
        "Food",
        gettext_noop("Food"),
        "utensils-crossed",
        (
            "Dish",
            "Cuisine",
            "Meal",
            "Fast food",
            "Snack",
            "Breakfast",
            "Lunch",
            "Dinner",
            "Brunch",
            "Junk food",
            "Fried food",
            "Italian food",
            "Seafood",
            "Baked goods",
            "Dessert",
            "Pizza",
        ),
    ),
    ClassicTag(
        "Dessert",
        gettext_noop("Dessert"),
        "cookie",
        ("Ice cream", "Cake", "Pastry", "Danish pastry", "Birthday cake"),
    ),
    ClassicTag("Ice cream", gettext_noop("Ice cream"), "ice-cream-cone"),
    ClassicTag(
        "Drink",
        gettext_noop("Drinks"),
        "cup-soda",
        (
            "Alcoholic beverage",
            "Juice",
            "Cocktail",
            "Beer",
            "Wine",
            "Coffee (drink)",
            "Tea",
            "Soft drink",
            "Distilled beverage",
            "Non-alcoholic beverage",
        ),
    ),
    ClassicTag("Pizza", gettext_noop("Pizza"), "pizza"),
    ClassicTag("Barbecue", gettext_noop("Barbecue"), "flame"),
    ClassicTag("Church", gettext_noop("Church"), "church"),
    ClassicTag("Castle", gettext_noop("Castle"), "castle"),
    ClassicTag(
        "Animal",
        gettext_noop("Animals"),
        "rabbit",
        (
            "Pet",
            "Dog",
            "Cat",
            "Bird",
            "Horse",
            "Wildlife",
            "Fish",
            "Insect",
            "Cattle",
            "Sheep",
            "Marine mammal",
        ),
    ),
    ClassicTag("Fish", gettext_noop("Fish"), "fish-symbol"),
    ClassicTag("Butterfly", gettext_noop("Butterfly"), "bug"),
    ClassicTag("Soccer", gettext_noop("Soccer"), "volleyball"),
    ClassicTag("Tennis", gettext_noop("Tennis"), "circle-dot"),
    ClassicTag("Surfing", gettext_noop("Surfing"), "waves"),
    ClassicTag("Underwater", gettext_noop("Underwater"), "fish"),
    ClassicTag("Dance", gettext_noop("Dance"), "footprints"),
    ClassicTag("Playground", gettext_noop("Playground"), "ferris-wheel"),
    ClassicTag("Waterfall", gettext_noop("Waterfall"), "droplets"),
    ClassicTag("Desert", gettext_noop("Desert"), "sun"),
    ClassicTag("Field", gettext_noop("Field"), "wheat"),
    ClassicTag("Train", gettext_noop("Train"), "train-front"),
    ClassicTag("Bus", gettext_noop("Bus"), "bus"),
    ClassicTag("Motorcycle", gettext_noop("Motorcycle"), "motorbike"),
    ClassicTag("Painting", gettext_noop("Painting"), "palette"),
    ClassicTag("Statue", gettext_noop("Statue"), "landmark"),
    ClassicTag("Fireworks", gettext_noop("Fireworks"), "sparkles"),
    ClassicTag("Halloween", gettext_noop("Halloween"), "ghost"),
)
