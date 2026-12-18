from rest_framework import serializers
from webapp.models import Table, Game, Location, Player


class GameSerializer(serializers.ModelSerializer):
    class Meta:
        model = Game
        fields = ['name', 'slug', 'description']


class TableSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source='display_title', read_only=True)
    location_name = serializers.CharField(source='location.name', read_only=True)
    game = GameSerializer(read_only=True)
    current_players = serializers.SerializerMethodField()

    class Meta:
        model = Table
        fields = ['title', 'status', 'slug', 'cover_url', 'description', 'location_name', 'date', 'time',
                  'current_players', 'max_players', 'unlimited_seats', 'game']

    def get_current_players(self, obj):
        return obj.players.count()
