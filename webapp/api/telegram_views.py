import hmac
import json
import logging
import secrets
from datetime import timedelta
from html import escape

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import JsonResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.utils import formats, timezone, translation
from django.utils.text import capfirst
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from webapp.models import LocationPerm, Location, Table, TelegramGroupConfig, TelegramSetupToken
from webapp.services.appointments import by_day, events_at
from webapp.services.telegram import miniapp_link, send_message
from webapp.views.event_views import upcoming_events_queryset

logger = logging.getLogger(__name__)

# The lines of a /tables reply, tables and events together
LISTING_LIMIT = 10


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_location_manager(user, location):
    if not user.is_authenticated:
        return False
    return location.has_permission(user.user_profile, LocationPerm.INFO)


# ── Webhook ───────────────────────────────────────────────────────────────────

@csrf_exempt
def telegram_webhook(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    # Without a configured secret anyone could post updates: refuse them all
    secret = request.headers.get('X-Telegram-Bot-Api-Secret-Token', '')
    if not settings.TELEGRAM_WEBHOOK_SECRET or not hmac.compare_digest(
            secret.encode(), settings.TELEGRAM_WEBHOOK_SECRET.encode()):
        return HttpResponseForbidden()

    try:
        update = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON'}, status=400)

    message = update.get('message') or update.get('my_chat_member')
    if not message:
        return JsonResponse({'ok': True})

    chat = message.get('chat', {})
    chat_id = chat.get('id')
    chat_title = chat.get('title', '')
    message_thread_id = message.get('message_thread_id')
    thread_title = (
        message.get('reply_to_message', {})
               .get('forum_topic_created', {})
               .get('name', '')
    )
    text = (message.get('text') or '').strip()

    if not chat_id or not text:
        return JsonResponse({'ok': True})

    # Strip @botname suffix Telegram adds in groups
    command = text.split('@')[0].split()[0].lower() if text.startswith('/') else ''
    args = text.split()[1:] if text.startswith('/') else []

    logger.info("Telegram command=%r chat_id=%s thread_id=%s thread_title=%r", command, chat_id, message_thread_id, thread_title)


    try:
        if command == '/setup':
            _handle_setup(chat_id, chat_title, args, message_thread_id, thread_title)
        elif command == '/tables':
            _handle_tables(chat_id, message_thread_id)
        elif command == '/join':
            _handle_join(chat_id, message_thread_id)
    except Exception:
        logger.exception("Error handling Telegram command %r", command)

    return JsonResponse({'ok': True})


def _handle_setup(chat_id, chat_title, args, message_thread_id=None, thread_title=''):
    if not args:
        send_message(chat_id, "Usa: <code>/setup &lt;token&gt;</code>", message_thread_id=message_thread_id)
        return

    token_str = args[0]
    try:
        token = TelegramSetupToken.objects.select_related('location').get(
            token=token_str,
            used=False,
            expires_at__gt=timezone.now(),
        )
    except TelegramSetupToken.DoesNotExist:
        send_message(chat_id, "❌ Token non valido o scaduto.\nGenera un nuovo token dalla pagina di gestione dell'associazione.", message_thread_id=message_thread_id)
        return

    existing = TelegramGroupConfig.objects.filter(chat_id=chat_id).first()
    if existing:
        existing.location = token.location
        existing.chat_title = chat_title
        existing.message_thread_id = message_thread_id
        existing.message_thread_title = thread_title
        existing.active = True
        existing.save(update_fields=['location', 'chat_title', 'message_thread_id', 'message_thread_title', 'active'])
        token.used = True
        token.save(update_fields=['used'])
        send_message(
            chat_id,
            f"✅ Bot configurato per <b>{escape(token.location.name)}</b>!\n\n"
            f"Usa /tables per l'elenco e /join per prenotare.",
            message_thread_id=message_thread_id,
        )
        return

    TelegramGroupConfig.objects.create(
        location=token.location,
        chat_id=chat_id,
        chat_title=chat_title,
        message_thread_id=message_thread_id,
        message_thread_title=thread_title,
    )
    token.used = True
    token.save(update_fields=['used'])

    send_message(
        chat_id,
        f"✅ Bot configurato per <b>{escape(token.location.name)}</b>!\n\n"
        f"Usa /tables per l'elenco e /join per prenotare.",
        message_thread_id=message_thread_id,
    )


def _config_for(chat_id):
    return TelegramGroupConfig.objects.select_related('location').filter(
        chat_id=chat_id, active=True
    ).first()


def _not_configured(chat_id, message_thread_id):
    send_message(
        chat_id,
        "⚠️ Questo gruppo non è ancora configurato.\n"
        "Chiedi a un gestore dell'associazione di generare un token dalla pagina di gestione.",
        message_thread_id=message_thread_id,
    )


def _create_table_button(location):
    base_url = f"{settings.SITE_PROTOCOL}://{settings.SITE_DOMAIN}"
    return {"text": "Crea un tavolo",
            "url": f"{base_url}/locations/{location.slug}/"}


def _miniapp_button(location):
    """URL button opening the Mini App.

    Deliberately a URL button and not a `web_app` one: inline `web_app` buttons
    are rejected in groups, while a t.me link opens the Mini App just the same.
    """
    link = miniapp_link(location)
    if not link:
        return None
    return {"text": "Tavoli ed eventi", "url": link}


def _handle_join(chat_id, message_thread_id=None):
    config = _config_for(chat_id)
    if not config:
        _not_configured(chat_id, message_thread_id)
        return

    location = config.location
    button = _miniapp_button(location)
    if not button:
        send_message(
            chat_id,
            "⚠️ La Mini App non è configurata. Contatta l'amministratore del sito.",
            message_thread_id=message_thread_id,
        )
        return

    send_message(
        chat_id,
        f"🎲 <b>{escape(location.name)}</b>\n\n"
        f"Apri l'elenco di tavoli ed eventi e prenota il tuo posto.",
        reply_markup={"inline_keyboard": [[button]]},
        message_thread_id=message_thread_id,
    )


def _handle_tables(chat_id, message_thread_id=None):
    config = _config_for(chat_id)
    if not config:
        _not_configured(chat_id, message_thread_id)
        return

    location = config.location
    items = _upcoming_items(location)

    miniapp_button = _miniapp_button(location)
    rows = [[miniapp_button]] if miniapp_button else []
    rows.append([_create_table_button(location)])

    if not items:
        # Still offer the app: it is where a table gets created or watched for,
        # and an empty listing is exactly when people go looking.
        send_message(
            chat_id,
            "Nessun tavolo o evento in programma al momento.",
            reply_markup={"inline_keyboard": rows},
            message_thread_id=message_thread_id,
        )
        return

    send_message(
        chat_id,
        _items_text(items),
        reply_markup={"inline_keyboard": rows},
        message_thread_id=message_thread_id,
        link_preview=False,
    )


def _seats_label(table):
    if table.unlimited_seats:
        return f"{table.total_players}/∞"
    label = f"{table.total_players}/{table.max_players}"
    return f"{label} · completo" if table.seats_available <= 0 else label


def _upcoming_items(location):
    """The location's open tables and its events, as (day, time, line): what its page lists under
    «Attività». An event is one line, on its next day, whatever the tables it has."""
    today = timezone.localdate()
    tables = list(
        Table.objects.public()
        .filter(location=location, date__gte=today, status=Table.OPEN)
        .select_related('game')
        .prefetch_related('player_set')
        .order_by('date', 'time')[:LISTING_LIMIT]
    )
    events = list(upcoming_events_queryset().filter(
        pk__in=events_at([location.pk]).values('pk'))[:LISTING_LIMIT])
    open_tables = dict(
        Table.objects.public()
        .filter(event__in=events, date__gte=today, status=Table.OPEN)
        .order_by().values_list('event_id').annotate(Count('pk')))

    items = []
    for kind, item in by_day(tables, events, today)[:LISTING_LIMIT]:
        if kind == 'table':
            items.append((item.date, item.time, _table_label(item)))
        else:
            day = next(d for d in item.sorted_dates if d.date >= today)
            items.append((day.date, day.opening_time, _event_label(item, open_tables.get(item.pk, 0))))
    return items


def _table_label(table):
    name = table.title_with_game
    return f"{escape(name)} · {_seats_label(table)}"


def _event_label(event, open_tables):
    url = f"{settings.SITE_PROTOCOL}://{settings.SITE_DOMAIN}{event.get_absolute_url()}"
    label = f'<a href="{escape(url)}">{escape(event.name)}</a>'
    if open_tables:
        label += " · 1 tavolo" if open_tables == 1 else f" · {open_tables} tavoli"
    return label


def _items_text(items):
    """The items grouped by day: a day header, then one compact line each."""
    lines = []
    current_day = None
    with translation.override('it'):
        for day, start, label in items:
            if day != current_day:
                current_day = day
                if lines:
                    lines.append("")
                lines.append(f"<b>{capfirst(formats.date_format(day, 'l j E').lower())}</b>")
            lines.append(f"{start.strftime('%H:%M')} · {label}" if start else label)
    return "\n".join(lines)


# ── Generate setup token ──────────────────────────────────────────────────────

@login_required
@require_POST
def generate_setup_token(request, slug):
    location = get_object_or_404(Location, slug=slug)

    if not _is_location_manager(request.user, location):
        return JsonResponse({'error': 'Forbidden'}, status=403)

    # Invalida i token precedenti non ancora usati per questa location
    TelegramSetupToken.objects.filter(location=location, used=False).update(used=True)

    token = TelegramSetupToken.objects.create(
        location=location,
        token=secrets.token_urlsafe(32),
        expires_at=timezone.now() + timedelta(hours=1),
    )

    return JsonResponse({
        'token': token.token,
        'expires_at': token.expires_at.isoformat(),
        'setup_command': f'/setup {token.token}',
    })
