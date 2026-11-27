"""
Bulk enrollment of students in an apprenticeship (Django admin).

The input is a text (pasted, or the content of a CSV file) with one student
per row: codice fiscale; last name; first name; email. Fields are separated
by ";" or ","; a header row and empty rows are ignored.

Students are identified by codice fiscale (User.taxpayer_id, or the
username, which in the final SAML configuration is the codice fiscale).
Missing users are created with username = taxpayer_id = codice fiscale, no
usable password, first name, last name and email (all required to create).
Existing users are never modified.

The import is made of two steps: `analyse` (the preview, which changes
nothing) and `apply` (which analyses again, since data may have changed in
the meantime, and saves everything in one transaction). Rows with errors
are skipped and never block the others. No email is sent.
"""
import csv
import dataclasses
import enum
import io
import re

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Upper
from django.utils.translation import gettext_lazy as _

from .models import Enrollment
from .services import logged

# Most rows accepted in one import.
MAX_ROWS = 2000

# Values of the first column that mark a header row.
HEADER_NAMES = {"codice fiscale", "codice_fiscale", "codicefiscale", "cf", "taxpayer_id", "taxpayer id"}

# Codice fiscale: 16 characters; the digit positions may be replaced by
# letters (omocodia).
TAXPAYER_ID_RE = re.compile(r"^[A-Z]{6}[0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{3}[A-Z]$")

# Values of the characters in odd positions (1st, 3rd, ...) for the check character.
_ODD_VALUES = {
    **dict(zip("0123456789", (1, 0, 5, 7, 9, 13, 15, 17, 19, 21))),
    **dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
        1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23,
    ))),
}


def _even_value(char):
    """Value of a character in an even position (2nd, 4th, ...) for the check character."""
    return int(char) if char.isdigit() else ord(char) - ord("A")


def normalize_taxpayer_id(value):
    """
    Normalizes a codice fiscale: no spaces, uppercase.

    Args:
        value: The codice fiscale as written.

    Returns:
        The normalized string.
    """
    return re.sub(r"\s+", "", value or "").upper()


def is_valid_taxpayer_id(value):
    """
    Checks the format and the check character of a normalized codice fiscale.

    Args:
        value: A normalized codice fiscale (see normalize_taxpayer_id).

    Returns:
        True if valid.
    """
    if not TAXPAYER_ID_RE.match(value):
        return False
    total = sum(
        _ODD_VALUES[char] if index % 2 == 0 else _even_value(char)
        for index, char in enumerate(value[:15])
    )
    return value[15] == chr(ord("A") + total % 26)


class RowStatus(enum.Enum):
    """Outcome of a row of the import."""

    ENROLL = "enroll"
    CREATE = "create"
    ENROLLED = "enrolled"
    INACTIVE = "inactive"
    ERROR = "error"

    @property
    def label(self):
        return {
            RowStatus.ENROLL: _("To enroll"),
            RowStatus.CREATE: _("New user, to enroll"),
            RowStatus.ENROLLED: _("Already enrolled"),
            RowStatus.INACTIVE: _("Already enrolled, enrollment not active (unchanged)"),
            RowStatus.ERROR: _("Error"),
        }[self]


@dataclasses.dataclass
class ImportRow:
    """A row of the import, with its outcome."""

    line: int
    taxpayer_id: str
    last_name: str = ""
    first_name: str = ""
    email: str = ""
    status: RowStatus = RowStatus.ERROR
    message: str = ""
    user: object = None

    @property
    def is_error(self):
        return self.status is RowStatus.ERROR


@dataclasses.dataclass
class ImportResult:
    """The analysed rows of an import, and the counts by outcome."""

    rows: list

    def count(self, status):
        return sum(1 for row in self.rows if row.status is status)

    @property
    def counts(self):
        return {status.value: self.count(status) for status in RowStatus}

    @property
    def to_save(self):
        """Rows that create an enrollment (and maybe a user)."""
        return [row for row in self.rows if row.status in (RowStatus.ENROLL, RowStatus.CREATE)]


def read_upload(uploaded_file):
    """
    Reads the text of an uploaded CSV file: UTF-8 (with or without BOM),
    else Windows-1252 (CSV saved by Excel).

    Args:
        uploaded_file: The UploadedFile.

    Returns:
        The text of the file.
    """
    content = uploaded_file.read()
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def parse(text):
    """
    Splits the input into rows (no database access).

    Args:
        text: The pasted text, or the content of the CSV file.

    Returns:
        The list of ImportRow (status not yet decided).

    Raises:
        ValidationError: If the input is empty or has too many rows.
    """
    text = (text or "").strip()
    if not text:
        raise ValidationError(_("Write or upload at least one student."))
    delimiter = ";" if ";" in text else ","
    rows = []
    for line, fields in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter), start=1):
        fields = [field.strip() for field in fields]
        if not any(fields):
            continue
        if not rows and fields[0].lower() in HEADER_NAMES:
            continue
        fields += [""] * (4 - len(fields))
        rows.append(ImportRow(
            line=line,
            taxpayer_id=normalize_taxpayer_id(fields[0]),
            last_name=fields[1],
            first_name=fields[2],
            email=fields[3],
        ))
    if not rows:
        raise ValidationError(_("Write or upload at least one student."))
    if len(rows) > MAX_ROWS:
        raise ValidationError(_("Too many rows: at most %(max)s per import.") % {"max": MAX_ROWS})
    return rows


def _creation_error(row):
    """Returns why a missing user cannot be created from a row, or ""."""
    missing = [
        str(label) for label, value in (
            (_("last name"), row.last_name), (_("first name"), row.first_name), (_("email"), row.email),
        ) if not value
    ]
    if missing:
        return _("User not found: to create it, also write %(fields)s.") % {"fields": ", ".join(missing)}
    try:
        validate_email(row.email)
    except ValidationError:
        return _("The email address is not valid.")
    User = get_user_model()
    for field, value in (("first_name", row.first_name), ("last_name", row.last_name)):
        if len(value) > User._meta.get_field(field).max_length:
            return _("The %(field)s is too long.") % {"field": User._meta.get_field(field).verbose_name}
    return ""


def analyse(apprenticeship, text, can_create_users=True):
    """
    Decides the outcome of each row, without changing anything.

    Args:
        apprenticeship: The Apprenticeship to enroll the students in.
        text: The pasted text, or the content of the CSV file.
        can_create_users: Whether the operator may create users; if not,
            rows of missing users are errors.

    Returns:
        An ImportResult.

    Raises:
        ValidationError: If the input is empty or has too many rows.
    """
    rows = parse(text)
    User = get_user_model()
    ids = {row.taxpayer_id for row in rows if row.taxpayer_id}
    # Users by codice fiscale, case insensitive, in one query.
    users = {}
    matching = User.objects.annotate(upper_taxpayer_id=Upper("taxpayer_id"), upper_username=Upper("username"))
    for user in matching.filter(Q(upper_taxpayer_id__in=ids) | Q(upper_username__in=ids)):
        for value in (user.upper_taxpayer_id, user.upper_username):
            if value in ids:
                users.setdefault(value, set()).add(user)
    enrollments = {
        enrollment.user_id: enrollment
        for enrollment in Enrollment.objects.filter(apprenticeship=apprenticeship)
    }
    seen = set()
    for row in rows:
        if not row.taxpayer_id:
            row.message = _("The codice fiscale is missing.")
        elif not is_valid_taxpayer_id(row.taxpayer_id):
            row.message = _("The codice fiscale is not valid.")
        elif row.taxpayer_id in seen:
            row.message = _("Duplicate: the codice fiscale is already in a previous row.")
        elif len(users.get(row.taxpayer_id, ())) > 1:
            row.message = _("More than one user has this codice fiscale: enroll the student individually.")
        elif row.taxpayer_id in users:
            row.user = next(iter(users[row.taxpayer_id]))
            enrollment = enrollments.get(row.user.pk)
            if enrollment is None:
                row.status = RowStatus.ENROLL
            elif enrollment.is_active:
                row.status = RowStatus.ENROLLED
            else:
                row.status = RowStatus.INACTIVE
        elif not can_create_users:
            row.message = _("User not found, and you are not allowed to create users.")
        else:
            row.message = _creation_error(row)
            if not row.message:
                row.status = RowStatus.CREATE
        if row.taxpayer_id:
            seen.add(row.taxpayer_id)
    return ImportResult(rows)


@logged
@transaction.atomic
def apply(apprenticeship, text, user, can_create_users=True):
    """
    Imports the enrollments: analyses the input again and, in one
    transaction, creates the missing users and the new enrollments.

    Args:
        apprenticeship: The Apprenticeship to enroll the students in.
        text: The pasted text, or the content of the CSV file.
        user: The staff User making the import.
        can_create_users: Whether the operator may create users.

    Returns:
        The ImportResult (rows to save have their user set).

    Raises:
        PermissionDenied: If the user is not staff.
        ValidationError: If the input is empty or has too many rows.
    """
    if not user.is_staff:
        raise PermissionDenied(_("Only staff users can import enrollments."))
    result = analyse(apprenticeship, text, can_create_users=can_create_users)
    User = get_user_model()
    for row in result.to_save:
        if row.status is RowStatus.CREATE:
            row.user = User(
                username=row.taxpayer_id,
                taxpayer_id=row.taxpayer_id,
                first_name=row.first_name,
                last_name=row.last_name,
                email=row.email,
            )
            row.user.set_unusable_password()
            row.user.save()
        Enrollment.objects.create(user=row.user, apprenticeship=apprenticeship)
    return result
