from django.contrib.auth.models import Group
from django.test import TestCase

from .models import User
from .templatetags.has_group import has_group


class UserTests(TestCase):
    def test_str_uses_last_and_first_name(self):
        user = User.objects.create_user(username="mrossi", first_name="Mario", last_name="Rossi")
        self.assertEqual(str(user), "Rossi Mario")

    def test_has_group(self):
        user = User.objects.create_user(username="mrossi")
        group = Group.objects.create(name="tutors")
        self.assertFalse(has_group(user, "tutors"))
        user.groups.add(group)
        self.assertTrue(has_group(user, "tutors"))
        self.assertFalse(has_group(user, "missing"))
        self.assertFalse(has_group(user, ""))

    def test_str_falls_back_to_username(self):
        self.assertEqual(str(User.objects.create_user(username="nobody")), "nobody")
        self.assertEqual(str(User.objects.create_user(username="only_last", last_name="Rossi")), "Rossi")
