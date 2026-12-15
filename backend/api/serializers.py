import math
import re

from rest_framework import serializers
from finance.models import Stock, InvestmentThesis, Estimate5Y, PortfolioItem, ValuationModel, PortfolioSnapshot
from django.contrib.auth.models import User


def json_safe(value):
    """Recursively replace NaN / Infinity floats with None.

    DRF's JSONRenderer uses ``allow_nan=False``, so a single non-finite float
    anywhere in the payload raises ``ValueError: Out of range float values are
    not JSON compliant`` and the whole list endpoint returns HTTP 500. Postgres
    stores those values without complaining, so bad rows can accumulate quietly.
    This keeps one poisoned record from taking the entire response down with it.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


class JsonSafeSerializerMixin:
    """Scrubs non-finite floats out of the serialized output."""

    def to_representation(self, instance):
        return json_safe(super().to_representation(instance))

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'username', 'first_name', 'last_name']

class Estimate5YSerializer(JsonSafeSerializerMixin, serializers.ModelSerializer):
    target_price = serializers.ReadOnlyField()
    implied_total_value = serializers.ReadOnlyField()
    implied_5y_return_pct = serializers.ReadOnlyField()
    implied_irr = serializers.ReadOnlyField()

    class Meta:
        model = Estimate5Y
        fields = '__all__'

class InvestmentThesisSerializer(serializers.ModelSerializer):
    analyst = UserSerializer(read_only=True)
    analyst_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='analyst', write_only=True
    )
    estimates_5y = Estimate5YSerializer(read_only=True)

    class Meta:
        model = InvestmentThesis
        fields = '__all__'

class ValuationModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = ValuationModel
        fields = ['model_data', 'updated_at']


class StockSerializer(JsonSafeSerializerMixin, serializers.ModelSerializer):
    theses = InvestmentThesisSerializer(many=True, read_only=True)
    valuation_model = ValuationModelSerializer(read_only=True)
    consensus_target_pe = serializers.ReadOnlyField()
    consensus_target_eps = serializers.ReadOnlyField()
    consensus_yield = serializers.ReadOnlyField()
    
    class Meta:
        model = Stock
        fields = '__all__'

class PortfolioSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = PortfolioSnapshot
        fields = '__all__'

def _asset_key(ticker):
    """'SDHA LN EQUITY' -> 'SDHA' (same rule as the performance engine's asset ids)."""
    t = re.sub(r'\s+(EQUITY|CORP|GOVT)$', '', ticker.strip(), flags=re.I)
    m = re.fullmatch(r'(\S+)\s+[A-Z]{2}', t)
    return (m.group(1) if m else t).upper()


def _alias_lookup():
    """Every name an asset goes by (asset id, Bloomberg tickers, ISIN) -> (expense_ratio, sub_class)."""
    from finance.models import AssetAlias
    out = {}
    for a in AssetAlias.objects.only('asset_id', 'tickers', 'isin', 'expense_ratio', 'sub_class'):
        val = (a.expense_ratio, a.sub_class or '')
        names = [a.asset_id, a.isin] + [t for t in (a.tickers or '').split(',')]
        for n in names:
            if n and n.strip():
                out.setdefault(n.strip().upper(), val)
    return out


class PortfolioItemSerializer(JsonSafeSerializerMixin, serializers.ModelSerializer):
    stock_details = StockSerializer(source='stock', read_only=True)
    # Yield net of the ETF's own fee. The yields typed / scraped into the upload sheet are
    # the ETF portfolio's average YTM, gross of the TER, which the fund pays inside the price.
    expense_ratio = serializers.SerializerMethodField()
    yield_net = serializers.SerializerMethodField()
    stock_id = serializers.PrimaryKeyRelatedField(
        queryset=Stock.objects.all(), source='stock', write_only=True, required=False, allow_null=True
    )
    total_cost = serializers.ReadOnlyField()
    current_value = serializers.ReadOnlyField()
    unrealized_pl = serializers.ReadOnlyField()
    unrealized_pl_pct = serializers.ReadOnlyField()
    # The list falls back to the last upload that carried prices, which is not always
    # today's (see PortfolioItemViewSet). The page says so, and needs the date to do it.
    snapshot_date = serializers.DateField(source='snapshot.date', read_only=True)
    snapshot_at = serializers.DateTimeField(source='snapshot.created_at', read_only=True)

    class Meta:
        model = PortfolioItem
        fields = '__all__'

    def _alias(self, obj):
        # One AssetAlias query per response, not per row: the list serializer's children
        # share the root's context dict.
        lookup = self.context.get('_alias_lookup') if isinstance(self.context, dict) else None
        if lookup is None:
            lookup = _alias_lookup()
            if isinstance(self.context, dict):
                self.context['_alias_lookup'] = lookup
        for key in ((obj.ticker or '').strip().upper(), _asset_key(obj.ticker or ''), (obj.isin or '').strip().upper()):
            if key and key in lookup:
                return lookup[key]
        return (None, '')

    def get_expense_ratio(self, obj):
        return self._alias(obj)[0]

    def get_yield_net(self, obj):
        ytw = obj.yield_to_worst
        if not ytw:
            return None
        ter, sub_class = self._alias(obj)
        if ter is not None:
            return ytw - ter / 100.0
        # A bond pays no fund fee: its yield is already net. An ETF without a TER on file
        # has an unknown net yield; say so instead of passing the gross figure off as net.
        is_etf = 'ETF' in sub_class or (obj.specific_type or '').endswith('Index')
        return None if is_etf else ytw

from finance.models import MoatScore, MoatRanking, HistCashTransaction, HistIndexPrice, AssetPositionHistOfficial, NAVPosition


class NAVPositionSerializer(serializers.ModelSerializer):
    class Meta:
        model = NAVPosition
        fields = '__all__'


class HistCashTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = HistCashTransaction
        fields = '__all__'


class HistIndexPriceSerializer(serializers.ModelSerializer):
    class Meta:
        model = HistIndexPrice
        fields = '__all__'


class AssetPositionHistOfficialSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssetPositionHistOfficial
        fields = '__all__'


class MoatScoreSerializer(serializers.ModelSerializer):
    analyst_name = serializers.CharField(source='analyst.username', read_only=True)
    total_score = serializers.ReadOnlyField()

    class Meta:
        model = MoatScore
        fields = '__all__'

class MoatRankingSerializer(serializers.ModelSerializer):
    analyst_name = serializers.CharField(source='analyst.username', read_only=True)

    class Meta:
        model = MoatRanking
        fields = '__all__'


# ── CRM Serializers ──────────────────────────────────────────────────────────

from api.models import CRMContact, CRMMeeting


class CRMContactSerializer(serializers.ModelSerializer):
    last_meeting = serializers.SerializerMethodField()
    next_meeting = serializers.SerializerMethodField()

    class Meta:
        model = CRMContact
        fields = [
            'id', 'name', 'role', 'company', 'contact_type', 'stage',
            'temperature', 'value', 'health', 'created_at', 'updated_at',
            'last_meeting', 'next_meeting',
        ]

    def get_last_meeting(self, obj):
        from datetime import date
        meeting = obj.meetings.filter(date__lte=date.today()).order_by('-date', '-time').first()
        return meeting.date.isoformat() if meeting else None

    def get_next_meeting(self, obj):
        from datetime import date
        meeting = obj.meetings.filter(date__gt=date.today()).order_by('date', 'time').first()
        return meeting.date.isoformat() if meeting else None


class CRMMeetingSerializer(serializers.ModelSerializer):
    attendee_ids = serializers.PrimaryKeyRelatedField(
        many=True, queryset=CRMContact.objects.all(),
        source='attendees', write_only=True, required=False,
    )
    attendees_detail = CRMContactSerializer(source='attendees', many=True, read_only=True)

    class Meta:
        model = CRMMeeting
        fields = [
            'id', 'title', 'description', 'date', 'time', 'meeting_type',
            'attendee_ids', 'attendees_detail', 'created_at', 'updated_at',
        ]

    def create(self, validated_data):
        attendees = validated_data.pop('attendees', [])
        meeting = CRMMeeting.objects.create(**validated_data)
        meeting.attendees.set(attendees)
        return meeting

    def update(self, instance, validated_data):
        attendees = validated_data.pop('attendees', None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        if attendees is not None:
            instance.attendees.set(attendees)
        return instance


# ── Investment committee serializers ─────────────────────────────────────────

from django.db import transaction

from api.models import CommitteeMeeting, CommitteeDecision, CommitteeActionItem


class CommitteeDecisionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommitteeDecision
        fields = [
            'id', 'asset', 'asset_class', 'action', 'target_weight_pct',
            'limit_price', 'rationale', 'owner', 'due_date', 'status', 'order',
        ]


class CommitteeActionItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommitteeActionItem
        fields = ['id', 'task', 'owner', 'due_date', 'done', 'order']


class OpenDecisionSerializer(serializers.ModelSerializer):
    """A still-open decision, carrying enough of its meeting to be actionable."""
    meeting_id = serializers.IntegerField(source='meeting.id', read_only=True)
    meeting_date = serializers.DateField(source='meeting.date', read_only=True)

    class Meta:
        model = CommitteeDecision
        fields = [
            'id', 'meeting_id', 'meeting_date', 'asset', 'asset_class', 'action',
            'target_weight_pct', 'limit_price', 'owner', 'due_date', 'status',
        ]


class CommitteeMeetingSerializer(serializers.ModelSerializer):
    decisions = CommitteeDecisionSerializer(many=True, required=False)
    action_items = CommitteeActionItemSerializer(many=True, required=False)
    author_name = serializers.SerializerMethodField()
    pending_count = serializers.SerializerMethodField()

    class Meta:
        model = CommitteeMeeting
        fields = [
            'id', 'date', 'title', 'attendees', 'status', 'stance',
            'macro_view', 'portfolio_view', 'risks', 'notes', 'target_allocation',
            'author', 'author_name', 'decisions', 'action_items', 'pending_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['author']

    def get_author_name(self, obj):
        if not obj.author:
            return ''
        full = f"{obj.author.first_name} {obj.author.last_name}".strip()
        return full or obj.author.username

    def get_pending_count(self, obj):
        open_states = (CommitteeDecision.STATUS_PENDING, CommitteeDecision.STATUS_PARTIAL)
        return sum(1 for d in obj.decisions.all() if d.status in open_states)

    def validate_target_allocation(self, value):
        if value in (None, ''):
            return None
        if not isinstance(value, dict):
            raise serializers.ValidationError("Expected an object of sleeve -> weight.")
        for sleeve, weight in value.items():
            if weight in (None, ''):
                continue
            try:
                float(weight)
            except (TypeError, ValueError):
                raise serializers.ValidationError(f"Weight for '{sleeve}' is not a number.")
        return value

    @transaction.atomic
    def create(self, validated_data):
        decisions = validated_data.pop('decisions', [])
        action_items = validated_data.pop('action_items', [])
        meeting = CommitteeMeeting.objects.create(**validated_data)
        self._write_children(meeting, decisions, action_items)
        return meeting

    @transaction.atomic
    def update(self, instance, validated_data):
        decisions = validated_data.pop('decisions', None)
        action_items = validated_data.pop('action_items', None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        self._write_children(instance, decisions, action_items)
        return instance

    @staticmethod
    def _write_children(meeting, decisions, action_items):
        # The client always PUTs the complete lists, so children are replaced
        # wholesale — a row deleted in the UI has to disappear here too. Row order
        # is taken from the payload rather than trusted from the client.
        if decisions is not None:
            meeting.decisions.all().delete()
            CommitteeDecision.objects.bulk_create([
                CommitteeDecision(meeting=meeting, **{**d, 'order': i})
                for i, d in enumerate(decisions)
            ])
        if action_items is not None:
            meeting.action_items.all().delete()
            CommitteeActionItem.objects.bulk_create([
                CommitteeActionItem(meeting=meeting, **{**a, 'order': i})
                for i, a in enumerate(action_items)
            ])
