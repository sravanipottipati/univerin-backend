import cloudinary


def https_image_url(value):
    """A Cloudinary image field as a full https address the app can load.

    Loaded from the database the field is a CloudinaryResource; set in code it
    can still be plain text (a Cloudinary name or a full address)."""
    if not value:
        return None
    if isinstance(value, str):
        if value.startswith('http://'):
            return 'https://' + value[len('http://'):]
        if value.startswith('https://'):
            return value
        return cloudinary.CloudinaryImage(value).build_url(secure=True)
    return value.build_url(secure=True)
