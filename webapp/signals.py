from time import sleep

from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.gis.geos import Point
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver
from django.contrib import messages
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _, activate

from webapp.emails import send_user_email_verification_code, send_notification_new_table, \
    send_email_notification_deleted_table, send_email_notification_new_player
from webapp.models import UserProfile, Player, Table, Notification, NotificationType, Comment, CommentType, \
    EventParticipant, EventParticipantDate, Event, EventDate, EventGame, Festival, FestivalDate, LocationPerm
from webapp.services import presence


@receiver(pre_delete, sender=EventDate)
def protect_event_program(sender, instance, origin, **kwargs):
    if isinstance(origin, EventDate) or getattr(origin, 'model', None) is EventDate:
        event = Event.objects.select_for_update().get(pk=instance.event_id)
        if event.organizer_location_id:
            instance.event = event
            removed = origin.values('pk') if getattr(origin, 'model', None) is EventDate else [instance.pk]
            instance.check_removal(
                replacing=getattr(instance, '_defer_last_date_check', False),
                removed=removed,
            )


@receiver(pre_delete, sender=FestivalDate)
def protect_festival_calendar(sender, instance, origin, **kwargs):
    direct = isinstance(origin, FestivalDate)
    bulk = getattr(origin, 'model', None) is FestivalDate
    if direct or bulk:
        festival = Festival.objects.select_for_update().get(pk=instance.festival_id)
        removed = origin.values('pk') if bulk else [instance.pk]
        festival.validate_unused_dates(festival.dates.filter(pk__in=removed).values('date'))
        if festival.is_published and not festival.dates.exclude(pk__in=removed).exists():
            raise ValidationError(_('A published festival needs at least one date.'))


@receiver(user_logged_out)
def on_user_logged_out(sender, request, user, **kwargs):
    # fail_silently: logging out does not always happen through a request that
    # went past the message middleware (the test client's logout, for one).
    messages.add_message(request, messages.SUCCESS, _('Successfully logged out.'),
                         fail_silently=True)


@receiver(user_logged_in)
def on_user_logged_in(sender, request, user, **kwargs):
    """Apply user's preferred language to session and complete any pending follow intent."""
    try:
        if hasattr(user, 'user_profile') and user.user_profile.preferred_language:
            lang_code = user.user_profile.preferred_language
            activate(lang_code)
            request.session['_language'] = lang_code
    except Exception:
        pass
    try:
        from webapp.services.follow_intent import complete_follow_intent
        complete_follow_intent(request, user)
    except Exception:
        pass


@receiver(post_save, sender=UserProfile)
def on_user_profile_saved(sender, instance, created, **kwargs):
    if settings.ENABLE_EMAIL_SIGNALS and created and not instance.is_email_verified:
        # Set by the signup form: the page the user was on
        send_user_email_verification_code(instance, next_url=getattr(instance, 'signup_next_url', ''))
    if created and instance.latitude and instance.longitude:
        instance.point = Point(float(instance.longitude), float(instance.latitude), srid=4326)
        instance.save()


@receiver(post_save, sender=Table)
def notify_followers_on_new_table(sender, instance, created, **kwargs):
    # Copies made by duplicate_table set the flag: a series of N tables would
    # otherwise notify every follower N times.
    if created and not getattr(instance, '_skip_follower_notification', False) and instance.location:
        location = instance.location
        recipient_ids = set(location.followers.values_list('user_profile_id', flat=True))
        # The location staff is notified too when the table could get a station:
        # send_queued_notifications adds the "assign a station" link to their mail.
        # Locations without stations only notify their followers.
        if instance.physical_table_id is None and not instance.event_id and location.physical_tables.exists():
            staff_ids = {profile.pk for profile in location.managers_with_permission(LocationPerm.ACTIVITIES)}
            recipient_ids |= staff_ids
        # The author knows about their own table, even when they follow the location.
        recipient_ids -= {None, instance.author_id}
        Notification.objects.bulk_create([
            Notification(
                recipient_id=recipient_id,
                notification_type=NotificationType.NEW_TABLE,
                table=instance,
                location=location,
            )
            for recipient_id in recipient_ids
        ])


@receiver(post_save, sender=Table)
def add_table_game_to_event_library(sender, instance, created, **kwargs):
    """A game played at an event belongs to its library. Only on creation or when
    the game changes: a game the managers removed must not come back on any save."""
    if instance.event_id and instance.game_id and (created or instance.tracker.has_changed('game')):
        EventGame.objects.get_or_create(event_id=instance.event_id, game_id=instance.game_id)


@receiver(m2m_changed, sender=Event.sponsor_locations.through)
def drop_removed_sponsors_from_event_games(sender, instance, action, reverse, **kwargs):
    """A location that no longer sponsors the event can't bring games to it."""
    if reverse or action not in ('post_remove', 'post_clear'):
        return
    (EventGame.sponsor_locations.through.objects
     .filter(eventgame__event=instance)
     .exclude(location__in=instance.sponsor_locations.all())
     .delete())


@receiver(pre_delete, sender=Table)
def notify_players_on_table_delete(sender, instance, **kwargs):
    """Invia una notifica a tutti i giocatori quando un tavolo viene cancellato"""
    if not instance.is_public:
        return
    players = Player.objects.filter(table=instance, user_profile__isnull=False).select_related('user_profile__user')
    for player in players:
        Notification.objects.create(
            recipient=player.user_profile,
            notification_type=NotificationType.TABLE_DELETED,
            message=_('The table "%(table_title)s" has been deleted by the organizer') % {
                'table_title': instance.title
            },
            location=instance.location,
        )
        send_email_notification_deleted_table(player.user_profile, instance)


@receiver(post_save, sender=Player)
def notify_players_on_new_player(sender, instance, created, **kwargs):
    if created and instance.user_profile_id and instance.table.is_public:
        players = instance.table.players.exclude(id=instance.user_profile.id)
        for player in players:
            Notification.objects.create(
                recipient=player,
                notification_type=NotificationType.NEW_PLAYER,
                table=instance.table,
                location=instance.table.location,
            )
            if player.notification_new_player:
                send_email_notification_new_player(player, instance.table, instance.user_profile)


@receiver(post_save, sender=Player)
def register_event_participation_on_join(sender, instance, created, **kwargs):
    """Keep automatic event registrations for events still using the legacy flow."""
    if created and instance.user_profile_id and instance.table.event_id and not instance.table.event.organizer_location_id:
        EventParticipant.objects.get_or_create(
            event_id=instance.table.event_id,
            user_profile_id=instance.user_profile_id,
        )


# NB: la notifica di aggiornamento leaderboard NON è più gestita qui via signal.
# Scattava a ogni Player.save() (N×(N-1) notifiche per un singolo riordino, che
# salva i player in loop). Ora è inviata una sola volta, in batch, da
# save_table_result (webapp/services/tables.py) — una notifica per destinatario.


@receiver(post_save, sender=Comment)
def notify_players_on_new_comments(sender, instance, created, **kwargs):
    # An event's comments notify nobody yet: only a table's players hear of theirs
    if created and instance.comment_type == CommentType.USER and instance.table_id and instance.table.is_public:
        players = instance.table.players.exclude(id=instance.author.id)
        for player in players:
            Notification.objects.create(
                recipient=player,
                notification_type=NotificationType.NEW_COMMENT,
                table=instance.table,
                location=instance.table.location,
                message=instance.content,
            )


@receiver(post_save, sender=Table)
def table_status_change_notifications(sender, instance, created, **kwargs):
    if created:
        return

    # 1) leaderboard_status → EDITABLE / NOT_EDITABLE
    from webapp.services.tables import leaderboard_available  # local import: avoid import cycles
    if instance.tracker.has_changed('leaderboard_status') and leaderboard_available(instance):
        old_lb = instance.tracker.previous('leaderboard_status')
        new_lb = instance.leaderboard_status

        if new_lb == Table.LEADERBOARD_EDITABLE:
            subject = _("Time to fill in the leaderboard!")
            message = _("The table “%(title)s” is now open for leaderboard entry.") % {
                'title': instance.title
            }
            for player in instance.players.all():
                Notification.objects.create(
                    recipient=player,
                    table=instance,
                    notification_type=NotificationType.LEADERBOARD_EDITABLE,
                    subject=subject,
                    message=message,
                )

        elif new_lb == Table.LEADERBOARD_NOT_EDITABLE:
            subject = _("Leaderboard locked")
            message = _("The leaderboard for table “%(title)s” has been locked. Check your score!") % {
                'title': instance.title
            }
            for player in instance.players.all():
                Notification.objects.create(
                    recipient=player,
                    table=instance,
                    notification_type=NotificationType.LEADERBOARD_CLOSED,
                    subject=subject,
                    message=message,
                )

    # 2) status → CLOSED
    if instance.tracker.has_changed('status'):
        old_status = instance.tracker.previous('status')
        new_status = instance.status

        if new_status == Table.CLOSED:
            subject = _("Table closed")
            message = _("The table “%(title)s” has been closed.") % {
                'title': instance.title
            }
            for player in instance.players.all():
                Notification.objects.create(
                    recipient=player,
                    table=instance,
                    notification_type=NotificationType.TABLE_CLOSED,
                    subject=subject,
                    message=message,
                )


# ── Presences held by a seat (services/presence.py): a table's seat holds its event's day, and the
# event's day its festival's. Kept here so that every way a seat comes or goes keeps them right.

@receiver(post_save, sender=Player)
def hold_the_day_on_join(sender, instance, created, **kwargs):
    if created and instance.user_profile_id and instance.table.event_id:
        presence.sync_seat(instance.user_profile_id, instance.table.event_id, instance.table.date)


@receiver(post_delete, sender=Player)
def free_the_day_on_leave(sender, instance, **kwargs):
    table = Table.objects.filter(pk=instance.table_id).values('event_id', 'date').first()
    if instance.user_profile_id and table and table['event_id']:
        presence.sync_seat(instance.user_profile_id, table['event_id'], table['date'])


@receiver(pre_save, sender=Table)
def remember_where_the_table_was(sender, instance, **kwargs):
    instance._presence_before = (Table.objects.filter(pk=instance.pk).values_list('event_id', 'date').first()
                                 if instance.pk else None)


@receiver(post_save, sender=Table)
def move_the_days_with_the_table(sender, instance, created, **kwargs):
    before = getattr(instance, '_presence_before', None)
    if not before or before == (instance.event_id, instance.date):
        return
    for profile_id in instance.player_set.exclude(user_profile=None).values_list('user_profile_id', flat=True):
        if before[0]:
            presence.sync_seat(profile_id, *before)
        if instance.event_id:
            presence.sync_seat(profile_id, instance.event_id, instance.date)


@receiver(pre_save, sender=Event)
def remember_what_holds_the_days(sender, instance, **kwargs):
    instance._presence_before = (Event.objects.filter(pk=instance.pk).values_list(
        'status', 'table_booking_enabled', 'festival_id').first() if instance.pk else None)


@receiver(post_save, sender=Event)
def resync_the_days_of_the_event(sender, instance, created, **kwargs):
    before = getattr(instance, '_presence_before', None)
    if not before or before == (instance.status, instance.table_booking_enabled, instance.festival_id):
        return
    presence.sync_event(instance, festival_ids={festival for festival in (before[2], instance.festival_id) if festival})


@receiver(post_save, sender=EventParticipantDate)
@receiver(post_delete, sender=EventParticipantDate)
def hold_the_festival_day(sender, instance, **kwargs):
    """A presence at an initiative holds its festival's day, however it was written (the panel, the
    admin, a seat); bulk writes call presence.sync_event_festival_days themselves."""
    who = EventParticipant.objects.filter(pk=instance.participant_id).values(
        'user_profile_id', 'event__festival_id').first()
    date = EventDate.objects.filter(pk=instance.event_date_id).values_list('date', flat=True).first()
    if who and date and who['event__festival_id']:
        presence.sync_festival_day(who['user_profile_id'], who['event__festival_id'], date)
