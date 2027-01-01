from django import template

register = template.Library()


@register.filter
def yen(value):
    return f"{value or 0:,}円"
