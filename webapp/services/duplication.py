"""Copies of a table or an event on new dates, from their duplicate pages.

The pieces both pages share live here, with the events' own rules; the tables' are in
services/tables.py (duplicate_table). A duplicate page lists dates
(partials/_duplicate_dates.html) and the server makes one copy per date.
"""

from django.db import transaction

from webapp.models import (
    Event, EventDate, EventGame, EventGameTag, EventTableCategory, PhysicalTable, PlayArea,
)

#: Most copies created in one go from a duplicate page.
MAX_DUPLICATES = 15


def inherited_image(source, draft, field):
    """The image the copies of `source` take from `draft`, read again under a lock on `source`.

    Untouched in the draft, it is the source's current one (it may have changed since the page was
    opened); the lock keeps anyone from replacing it, and deleting the file the copies share, until
    they are committed. Call it inside the transaction that creates them.
    """
    current = (type(source)._base_manager.select_for_update().order_by().filter(pk=source.pk)
               .values_list(field, flat=True).first())
    image = getattr(draft, field)
    if image and image._committed and image.name == getattr(source, field).name:
        return current
    return image


# ── Events ───────────────────────────────────────────────────────────────────

#: Fields a copy takes from its source; the status, the festival, the creator and the approval of
#: the venue's layout start fresh. The cover is handled apart (the copies share the file).
DUPLICATED_EVENT_FIELDS = (
    'name', 'type', 'description', 'organizer_location_id', 'venue_location_id', 'venue_name', 'address', 'city',
    'latitude', 'longitude', 'point', 'phone', 'email', 'catalog_mode', 'layout_mode', 'table_creation_permission',
    'table_join_permission',
    'leaderboard_enabled', 'enable_public_games', 'table_booking_enabled', 'participation_enabled',
    'show_participants', 'comments_enabled', 'custom_button_title', 'custom_button_subtitle', 'custom_button_url',
)


def can_duplicate_event(profile, event):
    """A location's event, for its managers (who may always create events there) and superusers.
    Legacy events, with no organizing location, are left out, and so are blocked ones: their copies
    would be drafts that the managers could publish, around the admin's block."""
    return bool(profile and event.organizer_location_id and event.status != Event.BLOCKED) and (
        profile.user.is_superuser or event.is_manager(profile))


def loses_venue_layout(event):
    """An event using the spaces of another location, by its approval: the approval is for this
    event only, so its copies have spaces of their own and ask again."""
    return event.layout_mode == Event.LayoutMode.VENUE and not event.is_at_organizer_location


def duplicate_event_draft(source):
    """An unsaved Event holding what a copy of `source` inherits, for the duplicate form to start
    from and edit."""
    draft = Event(**{field: getattr(source, field) for field in DUPLICATED_EVENT_FIELDS})
    if loses_venue_layout(source):
        draft.layout_mode = Event.LayoutMode.EVENT
    draft.cover = source.cover.name
    return draft


def duplicate_event(source, draft, dates, by):
    """Create one draft copy of `draft` per date in `dates` and return them, earliest first.

    Each date is a copy's first day: it gets the source's days at the same distance from it, with
    their hours. The copies take the source's sponsors, table staff, categories, own spaces and
    stations, and own game library; not its participants, its tables or its festival. Drafts
    notify nobody: the followers hear of each one when it is published.
    """
    values = {field: getattr(draft, field) for field in DUPLICATED_EVENT_FIELDS}
    days = list(source.dates.order_by('date').values_list('date', 'opening_time', 'closing_time'))
    first = days[0][0] if days else None
    copies = []
    with transaction.atomic():
        cover = inherited_image(source, draft, 'cover')
        for date in sorted(dates):
            event = Event(
                **values, creator=by, status=Event.DRAFT,
                # A fresh upload is stored once, by the first copy; the others reuse its file.
                cover=copies[0].cover.name if copies else cover,
            )
            event.save()
            copies.append(event)

        if days:
            EventDate.objects.bulk_create(
                EventDate(event=event, date=start + (day - first), opening_time=opening, closing_time=closing)
                for event, start in zip(copies, sorted(dates)) for day, opening, closing in days)
        else:  # an undated draft: the copy takes the chosen day, without hours
            EventDate.objects.bulk_create(EventDate(event=event, date=date) for event, date in zip(copies, sorted(dates)))

        for relation in (Event.sponsor_locations, Event.allowed_table_creators, Event.managers):
            _copy_m2m(relation, source, copies)
        _copy_rows(EventTableCategory, source, copies, 'name', 'order')
        areas = _copy_rows(PlayArea, source, copies, 'name', 'order')
        _copy_rows(PhysicalTable, source, copies, 'name', 'is_visible', 'order', parents={'play_area_id': areas})
        tags = _copy_rows(EventGameTag, source, copies, 'name', 'show_on_event_page', 'order')
        games = _copy_rows(EventGame, source.games.all(), copies, 'game_id', 'source_location_game_id')
        _copy_m2m(EventGame.tags, source.games.all(), copies, rows=games, targets=tags)
        _copy_m2m(EventGame.sponsor_locations, source.games.all(), copies, rows=games)
    return copies


def _copy_rows(model, source, copies, *fields, parents=None):
    """Copy `source`'s rows of `model` (an event's: `source` is the event, or a queryset of them) to
    every copy; `parents` maps a foreign key to {old pk: {copy: new pk}} to point the new rows at
    the copies' own. Returns {old pk: {copy: new pk}}."""
    rows = model.objects.filter(event=source) if isinstance(source, Event) else source
    rows = list(rows.order_by('pk').values('pk', *fields, *(parents or ())))
    if not rows:
        return {}
    new = model.objects.bulk_create(
        model(event=copy, **{field: row[field] for field in fields}, **{
            name: mapping[row[name]][copy] if row[name] else None for name, mapping in (parents or {}).items()})
        for copy in copies for row in rows)
    copied = {}
    for (copy, row), created in zip(((copy, row) for copy in copies for row in rows), new):
        copied.setdefault(row['pk'], {})[copy] = created.pk
    return copied


def _copy_m2m(relation, source, copies, rows=None, targets=None):
    """Copy a many-to-many relation: an event's (`relation` is the Event field), or of its rows
    (`source` a queryset of them, `rows` their copies by `_copy_rows`); `targets`, when the other
    side was copied too, points the links at the copies' own."""
    through = relation.through
    own, other = (field for field in through._meta.get_fields() if field.many_to_one)
    if rows is None:
        links = through.objects.filter(**{own.name: source}).values_list(other.attname, flat=True)
        through.objects.bulk_create(
            through(**{own.attname: copy.pk, other.attname: target}) for copy in copies for target in links)
        return
    links = through.objects.filter(**{f'{own.name}__in': source}).values_list(own.attname, other.attname)
    through.objects.bulk_create(
        through(**{own.attname: rows[row][copy], other.attname: targets[target][copy] if targets else target})
        for copy in copies for row, target in links)
