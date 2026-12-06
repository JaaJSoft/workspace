"""What the library read from a photo, kept when its bytes change and its
picture does not (a lossless conversion: ``FileUpdated.lossless_conversion_of``).

Each analysis is filed under the content hash it read, and one filed under
another hash is read again. For new bytes that show the same picture, each
function here files the analysis of the old bytes under the new hash instead,
as the upload pipeline offers it (the processors' ``carry_over``): the faces,
the people, the vectors and the automatic tags the user corrected stay as
they are, and nothing is decoded again. Each returns whether it kept
anything; with nothing to keep, the pipeline reads the photo as usual.
"""

from ..models import AppearanceAnalysis, FaceAnalysis, MediaItem, PhotoEmbedding


def carry_over_media_item(file_obj, previous_hash):
    return _rekey(MediaItem, "content_hash", file_obj, previous_hash)


def carry_over_sensitive(file_obj, previous_hash):
    return _rekey(MediaItem, "sensitive_hash", file_obj, previous_hash)


def carry_over_faces(file_obj, previous_hash):
    return _rekey(FaceAnalysis, "content_hash", file_obj, previous_hash)


def carry_over_appearances(file_obj, previous_hash):
    return _rekey(AppearanceAnalysis, "content_hash", file_obj, previous_hash)


def carry_over_embeddings(file_obj, previous_hash):
    # Their automatic tags were placed once per vector: the vector kept, a tag
    # the user took off stays off.
    return _rekey(PhotoEmbedding, "content_hash", file_obj, previous_hash)


def _rekey(model, field, file_obj, previous_hash):
    if not previous_hash or not file_obj.content_hash:
        return False
    return bool(
        model.objects.filter(file_id=file_obj.pk, **{field: previous_hash}).update(
            **{field: file_obj.content_hash}
        )
    )
