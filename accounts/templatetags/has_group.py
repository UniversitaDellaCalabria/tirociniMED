from django import template

register = template.Library()


@register.filter(name='has_group')
def has_group(user, group_name):
    """
    Checks if a user belongs to a group.

    Args:
        user: The user to check.
        group_name: The name of the group.

    Returns:
        True if the group exists and the user is a member, else False.
    """
    if not user or not group_name:
        return False
    return user.groups.filter(name=group_name).exists()
