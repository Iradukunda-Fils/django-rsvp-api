from django.urls import path

from events.views import EventDetailView, EventListView, EventRegistrationsView

urlpatterns = [
    path("events/", EventListView.as_view(), name="event-list"),
    path("events/<slug:slug>/", EventDetailView.as_view(), name="event-detail"),
    # Registrations are a sub-collection of the event: POST creates one.
    path("events/<slug:slug>/registrations/", EventRegistrationsView.as_view(), name="event-registrations"),
]
