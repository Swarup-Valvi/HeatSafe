from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from risk_engine.models import RiskAssessment
from risk_engine.serializers import RiskAssessmentSerializer
from risk_engine.services.risk_calculator import calculate_risk
from weather_data.services.open_meteo import (
    WeatherServiceError,
    fetch_weather_for_activity,
)

from .models import ActivityType, PlannedActivity
from .permissions import IsAdministrator, IsSupervisor
from .serializers import (
    ActivityTypeSerializer,
    PlannedActivitySerializer,
    RescheduleActivitySerializer,
)

from weather_data.services.safer_times import (
    SaferTimeServiceError,
    get_safer_time_slots,
)

class ActivityTypeViewSet(viewsets.ModelViewSet):
    serializer_class = ActivityTypeSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = ActivityType.objects.all()

        if self.request.user.role == "SUPERVISOR":
            return queryset.filter(is_active=True)

        return queryset

    def get_permissions(self):
        admin_actions = [
            "create",
            "update",
            "partial_update",
            "destroy",
        ]

        if self.action in admin_actions:
            return [
                IsAuthenticated(),
                IsAdministrator(),
            ]

        return [IsAuthenticated()]


class PlannedActivityViewSet(viewsets.ModelViewSet):
    serializer_class = PlannedActivitySerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = (
            PlannedActivity.objects
            .select_related(
                "supervisor",
                "activity_type",
            )
            .prefetch_related("assessments")
        )

        user = self.request.user

        if user.role == "ADMINISTRATOR":
            return queryset

        return queryset.filter(supervisor=user)

    def get_permissions(self):
        supervisor_actions = [
            "create",
            "update",
            "partial_update",
            "destroy",
            "reschedule",
            "assess",
        ]

        if self.action in supervisor_actions:
            return [
                IsAuthenticated(),
                IsSupervisor(),
            ]

        return [IsAuthenticated()]

    def perform_create(self, serializer):
        serializer.save(
            supervisor=self.request.user,
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="assess",
    )
    @transaction.atomic
    def assess(self, request, pk=None):
        activity = self.get_object()

        try:
            weather_record = fetch_weather_for_activity(
                activity
            )

            assessment_data = calculate_risk(
                activity=activity,
                temperature=weather_record.temperature,
                feels_like=weather_record.feels_like,
                humidity=weather_record.humidity,
                uv_index=weather_record.uv_index,
                wind_speed=weather_record.wind_speed,
            )

        except WeatherServiceError as error:
            return Response(
                {
                    "detail": str(error),
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        except ValueError as error:
            return Response(
                {
                    "detail": str(error),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        assessment = RiskAssessment.objects.create(
            activity=activity,
            weather_record=weather_record,
            **assessment_data,
        )

        activity.status = PlannedActivity.Status.ASSESSED

        activity.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        refreshed_activity = (
            PlannedActivity.objects
            .select_related(
                "supervisor",
                "activity_type",
            )
            .prefetch_related("assessments")
            .get(pk=activity.pk)
        )

        return Response(
            {
                "activity": PlannedActivitySerializer(
                    refreshed_activity,
                    context={"request": request},
                ).data,
                "weather": {
                    "id": weather_record.id,
                    "location": weather_record.location,
                    "recorded_at": weather_record.recorded_at,
                    "temperature": weather_record.temperature,
                    "feels_like": weather_record.feels_like,
                    "humidity": weather_record.humidity,
                    "uv_index": weather_record.uv_index,
                    "wind_speed": weather_record.wind_speed,
                    "condition": weather_record.condition,
                    "source": weather_record.source,
                    "status": weather_record.status,
                },
                "assessment": RiskAssessmentSerializer(
                    assessment,
                    context={"request": request},
                ).data,
            },
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="reschedule",
    )
    @transaction.atomic
    def reschedule(self, request, pk=None):
        activity = self.get_object()

        serializer = RescheduleActivitySerializer(
            data=request.data,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        new_start_time = serializer.validated_data[
            "start_time"
        ]

        if activity.original_start_time is None:
            activity.original_start_time = (
                activity.start_time
            )

        activity.start_time = new_start_time
        activity.status = PlannedActivity.Status.RESCHEDULED

        activity.save(
            update_fields=[
                "original_start_time",
                "start_time",
                "status",
                "updated_at",
            ]
        )

        return Response(
            PlannedActivitySerializer(
                activity,
                context={"request": request},
            ).data,
            status=status.HTTP_200_OK,
        )
        
    @action(
    detail=True,
    methods=["get"],
    url_path="safer-times",
    )
    def safer_times(self, request, pk=None):
        activity = self.get_object()

        try:
            slots = get_safer_time_slots(
                activity
            )

        except SaferTimeServiceError as error:
            return Response(
                {
                    "detail": str(error),
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        except ValueError as error:
            return Response(
                {
                    "detail": str(error),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "activity": {
                    "id": activity.id,
                    "activity_type":
                        activity.activity_type.name,
                    "location":
                        activity.location,
                    "activity_date":
                        activity.activity_date,
                    "start_time":
                        activity.start_time,
                    "duration_hours":
                        activity.duration_hours,
                },

                "slots": slots,
            },
            status=status.HTTP_200_OK,
        )