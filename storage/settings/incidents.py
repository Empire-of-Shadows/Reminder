"""ImperialReminder's one ``PermissionIncidents`` store (bot-owned seam, 2026-12-29).

A reminder or countdown the bot could not post for a missing permission is recorded per
server and feature in ``ImperialReminder.PermissionIncidents`` (registry key
``permission_incidents``). The runtime guard (``storage.permissions.guard``) records into
this instance and the admin panel reads the same one
(``admin/settings/bindings.PERMISSION_INCIDENTS``): the store remembers what it already
closed only while every reader and writer in the process shares it.

Built on first use, because the collection exists only after ``db_manager.initialize()``.
"""

from __future__ import annotations

from storage.permissions import ProcessIncidents

#: The registry key of the incident collection.
INCIDENTS_COLLECTION_KEY = "permission_incidents"

#: The process-wide incident store (``get_incidents()``).
get_incidents = ProcessIncidents(INCIDENTS_COLLECTION_KEY)
