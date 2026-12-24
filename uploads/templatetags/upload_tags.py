import posixpath

from django import template

register = template.Library()


@register.filter
def filename(file):
    """The name of a saved file without the directory, e.g. ``report.txt``."""
    return posixpath.basename(file.name)
