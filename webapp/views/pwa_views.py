import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from webapp.models import PushSubscription

logger = logging.getLogger(__name__)

# The browsers' push services: the server POSTs to the endpoint, so any other host is refused
PUSH_SERVICE_HOSTS = ('fcm.googleapis.com', 'push.services.mozilla.com', 'push.apple.com', 'notify.windows.com')


def is_push_service_endpoint(endpoint):
    if not isinstance(endpoint, str) or not endpoint:
        return False
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname or ''
    if parts.scheme != 'https' or port is not None or parts.username or parts.password:
        return False
    return any(host == allowed or host.endswith('.' + allowed) for allowed in PUSH_SERVICE_HOSTS)


def manifest_json(request):
    return render(request, 'pwa/manifest.json', content_type='application/manifest+json')


def service_worker_js(request):
    return render(request, 'pwa/service-worker.js', content_type='application/javascript')


@login_required
@require_http_methods(['POST', 'DELETE'])
def push_subscribe(request):
    user_profile = request.user.user_profile
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid json'}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({'error': 'invalid subscription'}, status=400)

    if request.method == 'DELETE':
        endpoint = body.get('endpoint', '')
        if not isinstance(endpoint, str) or not endpoint:
            return JsonResponse({'error': 'invalid subscription'}, status=400)
        PushSubscription.objects.filter(user_profile=user_profile, endpoint=endpoint).delete()
        return JsonResponse({'status': 'unsubscribed'})

    endpoint = body.get('endpoint', '')
    keys = body.get('keys')
    if not isinstance(keys, dict):
        return JsonResponse({'error': 'invalid subscription'}, status=400)
    p256dh = keys.get('p256dh', '')
    auth = keys.get('auth', '')

    if (not isinstance(p256dh, str) or not isinstance(auth, str)
            or not p256dh or not auth or not is_push_service_endpoint(endpoint)):
        return JsonResponse({'error': 'invalid subscription'}, status=400)

    PushSubscription.objects.update_or_create(
        user_profile=user_profile,
        endpoint=endpoint,
        defaults={'p256dh': p256dh, 'auth': auth},
    )
    return JsonResponse({'status': 'subscribed'})
