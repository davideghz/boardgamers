import json
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.text import slugify
from django.utils.translation import gettext

from webapp.models import (
    Banner, Event, EventParticipantDate, Festival, FestivalDate, Location, Player, Sponsor, UserProfile,
)
from webapp.services import presence

NEW_FESTIVAL = 'new_festival'
#: Mapping keys that describe the festival a new_festival row creates.
NEW_FESTIVAL_KEYS = ('festival_type', 'site_banner')


def valid_id(value):
    return type(value) is int and 0 < value < 2**63


def read_mappings(path):
    try:
        rows = json.loads(Path(path).read_text(encoding='utf-8'))['events']
        if not isinstance(rows, list):
            raise TypeError
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise CommandError('Expected the JSON report produced by audit_legacy_events.') from exc
    ids = set()
    for row in rows:
        if not (isinstance(row, dict) and valid_id(row.get('event_id')) and isinstance(row.get('slug'), str)
                and row['slug'] and isinstance(row.get('mapping'), dict)):
            raise CommandError('Each row must contain a positive event_id, its audit slug and a mapping object.')
        if row['event_id'] in ids:
            raise CommandError(f"Duplicate event ID {row['event_id']}.")
        ids.add(row['event_id'])
    return sorted(rows, key=lambda row: row['event_id'])


def festival_slug(row):
    """The festival a row joins: the one it names. A new festival takes its event's slug by default."""
    mapping = row['mapping']
    if mapping.get('classification') == NEW_FESTIVAL:
        return mapping.get('festival_slug') or row['slug']
    return mapping.get('festival_slug')


def festival_days(festival):
    if festival.pk is None:
        return {day for day, _opening, _closing in festival.planned_dates}
    return set(festival.dates.values_list('date', flat=True))


def coordinate(value, limit):
    try:
        number = Decimal(str(value).strip()).quantize(Decimal('1e-8'))
    except (InvalidOperation, ValueError):
        return None
    return number if abs(number) <= limit else None


def festival_contacts(event):
    """Phone, email and website (the legacy custom button usually points to the organizers' own site),
    each only if the festival's field accepts it; then the names of those left out."""
    contacts, left_out = {}, []
    for name, value in (('phone', event.phone), ('email', event.email or ''), ('website', event.custom_button_url)):
        try:
            contacts[name] = Festival._meta.get_field(name).clean(value, None)
        except ValidationError:
            contacts[name] = None if name == 'phone' else ''
            left_out.append(name)
    return contacts, left_out


def plan_festival(row, event, slug, venue_id, venue_name):
    """The festival a legacy event becomes the first initiative of, unsaved: made of the event's own
    name, slug, description, cover, venue, days, contacts, owner and managers."""
    mapping = row['mapping']
    kind = mapping.get('festival_type', Festival.Type.FESTIVAL)
    if kind not in Festival.Type.values:
        raise ValueError(f'festival_type must be one of: {", ".join(Festival.Type.values)}.')
    site_banner = mapping.get('site_banner', False)
    if not isinstance(site_banner, bool):
        raise ValueError('site_banner must be true or false.')
    if not isinstance(slug, str) or slugify(slug) != slug or slug in Festival.reserved_slugs:
        raise ValueError('festival_slug must be a valid slug.')
    published = event.is_published
    contacts, left_out = festival_contacts(event)
    festival = Festival(
        name=event.name, slug=slug, description=event.description, cover=event.cover.name or None,
        venue_location_id=venue_id, venue_name=venue_name, address=event.address or '', city=event.city or '',
        latitude=coordinate(event.latitude, 90), longitude=coordinate(event.longitude, 180),
        creator_id=event.creator_id, type=kind, **contacts, participation_enabled=event.participation_enabled,
        show_participants=event.show_participants, status=Event.PUBLISHED if published else Event.DRAFT,
        # The approver is set on --apply; the date already lets published initiatives join it.
        approved_at=timezone.now() if published else None,
    )
    festival.left_out = left_out
    festival.planned_dates = list(event.dates.order_by('date').values_list('date', 'opening_time', 'closing_time'))
    festival.planned_managers = list(dict.fromkeys(
        pk for pk in (event.creator_id, *event.managers.order_by('pk').values_list('pk', flat=True)) if pk))
    if published:
        missing = []
        if not festival.planned_dates:
            missing.append('dates')
        if any(opening is None or closing is None for _day, opening, closing in festival.planned_dates):
            missing.append('opening and closing times for each date')
        if not (venue_id or (venue_name.strip() and festival.address.strip()
                             and festival.latitude is not None and festival.longitude is not None)):
            missing.append("a venue: venue_location_id, or a venue_name with the event's address and coordinates")
        if not festival.description.strip():
            missing.append('a description')
        if missing:
            raise ValueError(f'The new festival would be published, and needs {"; ".join(missing)}.')
    try:
        festival.full_clean(exclude=['cover', 'venue_location', 'creator', 'approved_by', 'cancelled_by'])
    except ValidationError as exc:
        raise ValueError(f'The new festival is not valid: {"; ".join(exc.messages)}') from exc
    festival.banner_key = None
    if site_banner:
        festival.banner_key = f'festival-{slug}'[:80]
        if Banner.objects.filter(key=festival.banner_key).exists():
            raise ValueError(f'A banner with the key {festival.banner_key} already exists.')
        if not festival.planned_dates or festival.planned_dates[-1][0] < timezone.localdate():
            raise ValueError('The festival is over: its site banner would never be shown.')
    return festival


def validate(row, event, festivals):
    mapping = row['mapping']
    organizer_id = mapping.get('organizer_location_id')
    venue_id = mapping.get('venue_location_id')
    venue_name = mapping.get('venue_name', event.venue_name)
    classification = mapping.get('classification')
    slug = festival_slug(row)
    if row['slug'] != event.slug:
        raise ValueError('Event slug changed since the audit.')
    if not valid_id(organizer_id) or not Location.objects.filter(pk=organizer_id).exists():
        raise ValueError('Choose an existing organizer_location_id.')
    if venue_id is not None and (not valid_id(venue_id) or not Location.objects.filter(pk=venue_id).exists()):
        raise ValueError('venue_location_id must identify a registered location.')
    if not isinstance(venue_name, str) or len(venue_name) > 255:
        raise ValueError('venue_name must be a string of up to 255 characters.')
    if classification not in ('standalone', 'festival_child', NEW_FESTIVAL) or (
            classification == 'standalone' and slug not in (None, '')):
        raise ValueError('Choose standalone, festival_child with an existing festival_slug, or new_festival.')
    if classification != NEW_FESTIVAL and any(key in mapping for key in NEW_FESTIVAL_KEYS):
        raise ValueError(f'{" and ".join(NEW_FESTIVAL_KEYS)} only go with new_festival.')
    if classification == NEW_FESTIVAL:
        existing = festivals.get(slug) if isinstance(slug, str) else None
        if existing is None:
            if event.organizer_location_id:
                raise ValueError('Event has already been assigned with different values.')
            festivals[slug] = plan_festival(row, event, slug, venue_id, venue_name)
        elif existing.pk is None:
            raise ValueError(f'Another row creates the festival {slug} already.')
        elif event.festival_id != existing.pk:
            raise ValueError(f'A festival with the slug {slug} exists already: map the event as its festival_child.')
    if classification == 'festival_child' and (not isinstance(slug, str) or slug not in festivals):
        raise ValueError('The festival_slug does not identify a festival.')
    festival = festivals[slug] if classification != 'standalone' else None
    festival_id = festival.pk if festival else None
    if event.organizer_location_id:
        venue_conflict = ('venue_location_id' in mapping and event.venue_location_id != venue_id) or (
            'venue_name' in mapping and event.venue_name != venue_name)
        # A festival still to create can't be the one it already joined.
        planned = festival is not None and festival.pk is None
        if (event.organizer_location_id != organizer_id or event.festival_id != festival_id or venue_conflict
                or planned):
            raise ValueError('Event has already been assigned with different values.')
        return None

    date_ids = dict(event.dates.values_list('date', 'pk'))
    missing = list(event.tables.exclude(date__in=date_ids).order_by('pk').values_list('pk', 'date'))
    if missing:
        details = ', '.join(f'#{pk} ({day.isoformat()})' for pk, day in missing)
        raise ValueError(f'Tables outside the event calendar: {details}. Fix their dates or add the corresponding days.')
    if festival:
        if event.is_published and (not festival.is_published or not festival.approved_at):
            raise ValueError('A public legacy event needs an admin-approved festival.')
        unmatched = sorted(date_ids.keys() - festival_days(festival))
        if unmatched:
            raise ValueError(f'Days outside the festival calendar: {", ".join(day.isoformat() for day in unmatched)}.')

    return {
        'organizer_location_id': organizer_id,
        'venue_location_id': venue_id if 'venue_location_id' in mapping else event.venue_location_id,
        'venue_name': venue_name,
        'festival_id': festival_id,
        'catalog_mode': Event.CATALOG_SELECTED,
    }


def lost_access(event, organizer_id):
    """The profiles that manage the event, or create its tables, only until it gets its organizer."""
    organizer = Location.objects.get(pk=organizer_id)
    profiles = UserProfile.objects.filter(user__is_superuser=False).exclude(pk=organizer.creator_id).exclude(
        pk__in=organizer.managers.values('pk')).order_by('pk')
    managers = profiles.filter(Q(pk=event.creator_id) | Q(pk__in=event.managers.values('pk')))
    creators = profiles.filter(pk__in=event.allowed_table_creators.values('pk')).exclude(pk__in=managers.values('pk'))
    return (('manage the event', list(managers)), ('create tables', list(creators)))


def reconstruct_dates(event):
    participants = dict(event.participants.values_list('user_profile_id', 'pk'))
    day_ids = dict(event.dates.values_list('date', 'pk'))
    bookings = Player.objects.filter(table__event=event, table__date__in=day_ids, user_profile_id__in=participants)
    EventParticipantDate.objects.bulk_create([
        EventParticipantDate(participant_id=participants[person], event_date_id=day_ids[day], chosen=False)
        for person, day in bookings.order_by().values_list('user_profile_id', 'table__date').distinct()
    ], ignore_conflicts=True)


def link_sponsors(locations, festival):
    for location in locations:
        sponsor = Sponsor.objects.filter(location=location).order_by('pk').first()
        if sponsor is None:
            website = location.website or ''
            try:
                Sponsor._meta.get_field('website').run_validators(website)
            except ValidationError:
                website = ''
            sponsor = Sponsor.objects.create(location=location, name=location.name,
                                             logo=location.cover.name if location.cover else '',
                                             website=website)
        festival.sponsors.add(sponsor)


def hold_festival_days(event):
    """The festival's days its initiative's participants are at (services/presence.py): the reconstructed
    days are bulk-created, so no signal brings them up to the festival."""
    for profile_id in event.participants.values_list('user_profile_id', flat=True):
        presence.sync_event_festival_days(profile_id, event)


def create_banner(festival):
    """An inactive site banner for a new festival still to come, as docs/banners.md: the admin enables it."""
    last_day = max(festival_days(festival))
    with translation.override(settings.LANGUAGE_CODE):
        url = festival.get_absolute_url()
    banner = Banner(
        key=festival.banner_key, cover=festival.cover.name or '', action_url=url, is_active=False,
        ends_at=timezone.make_aware(datetime.combine(last_day + timedelta(days=1), time.min)),
    )
    for language, _name in settings.LANGUAGES:
        with translation.override(language):
            setattr(banner, f'title_{language}', festival.name[:150])
            setattr(banner, f'message_{language}', ' · '.join(filter(None, [festival.schedule_label, festival.city])))
            setattr(banner, f'action_label_{language}', gettext('See the festival'))
    banner.full_clean(exclude=['cover'])
    banner.save()


def create_festival(festival, approver):
    """Save a planned festival with its days, managers and site banner. Written here, not through the
    services that publish and link festivals: those notify followers, and these are past events."""
    if festival.is_published:
        festival.approved_by = approver
    festival.save()
    FestivalDate.objects.bulk_create([
        FestivalDate(festival=festival, date=day, opening_time=opening, closing_time=closing)
        for day, opening, closing in festival.planned_dates
    ])
    festival.managers.add(*festival.planned_managers)
    if festival.banner_key:
        create_banner(festival)


class Command(BaseCommand):
    help = ('Validate a reviewed audit_legacy_events report. By default performs a dry run. '
            'Use --apply to write the assignments atomically. Existing events keep their IDs, '
            'URLs and publication status. Optional mapping keys: venue_location_id and venue_name. '
            'new_festival creates a festival from the event (festival_slug defaults to its slug; '
            'festival_type: festival, fair or convention; site_banner: an inactive banner for one still '
            'to come) and makes the event its first initiative; festival_child rows can join it.')
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('mapping_file')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--require-complete', action='store_true',
                            help='Fail if the report omits any event that still needs an organizer.')
        parser.add_argument('--approved-by', metavar='USERNAME',
                            help='The admin recorded as approving the new festivals that are published.')

    @transaction.atomic
    def handle(self, *args, **options):
        # The new festivals first, so that festival_child rows in the same report can join them.
        rows = sorted(read_mappings(options['mapping_file']),
                      key=lambda row: row['mapping'].get('classification') != NEW_FESTIVAL)
        ids = [row['event_id'] for row in rows]
        slugs = {slug for slug in map(festival_slug, rows) if isinstance(slug, str)}
        events = Event.objects.filter(pk__in=ids).order_by('pk')
        festivals = Festival.objects.filter(slug__in=slugs).order_by('pk')
        if options['apply']:
            events = events.select_for_update()
            festivals = festivals.select_for_update()
        events = {event.pk: event for event in events}
        festivals = {festival.slug: festival for festival in festivals}
        errors = []
        changes = []
        for row in rows:
            pk = row['event_id']
            if pk not in events:
                errors.append(f'Event {pk} no longer exists.')
                continue
            try:
                values = validate(row, events[pk], festivals)
            except ValueError as exc:
                errors.append(f'Event {pk}: {exc}')
            else:
                if values:
                    standalone = row['mapping']['classification'] == 'standalone'
                    changes.append((events[pk], None if standalone else festival_slug(row), values))
        unmapped = list(Event.objects.filter(organizer_location__isnull=True).exclude(pk__in=ids)
                        .order_by('pk').values_list('pk', flat=True))
        if unmapped and options['require_complete']:
            errors.append(f'Events missing from the mapping: {unmapped}.')
        planned = [festival for festival in festivals.values() if festival.pk is None]
        approver = None
        if any(festival.is_published for festival in planned):
            approver = User.objects.filter(username=options['approved_by'] or '').first()
            if approver is None or not Festival.can_approve(approver):
                errors.append('Publishing new festivals needs --approved-by with the username of an admin.')
        if errors:
            raise CommandError('\n'.join(errors))
        if options['apply']:
            sponsor_ids = {
                event.pk: list(event.sponsor_locations.values_list('pk', flat=True))
                for event, slug, _ in changes if slug
            }
            # A sponsor location can be shared across independently migrated batches.
            location_ids = {pk for ids in sponsor_ids.values() for pk in ids}
            locations = Location.objects.select_for_update(no_key=True).filter(pk__in=location_ids).order_by('pk')
            sponsor_locations = {location.pk: location for location in locations}
            if location_ids - sponsor_locations.keys():
                raise CommandError('A legacy sponsor location was removed while applying the mapping. Run a new audit.')
            for festival in planned:
                create_festival(festival, approver)
            for event, slug, values in changes:
                if slug:
                    values['festival_id'] = event.festival_id = festivals[slug].pk
                # The slug and legacy relations stay attached to the same record.
                Event.objects.filter(pk=event.pk).update(**values)
                reconstruct_dates(event)
                if slug:
                    hold_festival_days(event)
            # Once every event has its organizer: those of a festival's initiatives are on its page
            # already, under «In partnership with», so they don't become its sponsors too.
            for event, slug, values in changes:
                if slug:
                    festival = festivals[slug]
                    organizers = set(festival.events.values_list('organizer_location_id', flat=True))
                    link_sponsors([sponsor_locations[pk] for pk in sponsor_ids[event.pk] if pk not in organizers],
                                  festival)
        mode = 'Applied' if options['apply'] else 'Dry run'
        self.stdout.write(f'{mode}: {len(changes)} assignment(s), {len(rows) - len(changes)} already assigned, '
                          f'{len(unmapped)} unassigned event(s) outside the report.')
        new_slugs = {festival.slug for festival in planned}
        for event, slug, values in changes:
            new = slug in new_slugs
            if new:
                festival = festivals[slug]
                destination = f'new {festival.type} {slug} ({"published" if festival.is_published else "draft"})'
            else:
                destination = f'festival {slug}' if slug else 'standalone'
            self.stdout.write(f'  {event.pk} ({event.slug}): {destination}, organizer #{values["organizer_location_id"]}')
            if new and festival.left_out:
                self.stdout.write(f'    Not valid, so not copied to the festival: {", ".join(festival.left_out)}')
            if new and festival.banner_key:
                self.stdout.write(f'    Site banner {festival.banner_key}, inactive until an admin enables it')
            for permission, profiles in lost_access(event, values['organizer_location_id']):
                if profiles:
                    names = ', '.join(f'{profile.nickname} (#{profile.pk})' for profile in profiles)
                    kept = ' (they keep managing the festival)' if new and permission == 'manage the event' else ''
                    self.stdout.write(f'    Can no longer {permission}: {names}{kept}')
        if unmapped:
            self.stdout.write(f'Events missing from the mapping: {unmapped}.')
