# Shared schemas

This package contains validated data contracts shared by API routes and application services. `care_event.py` defines allowed care-event types, input validation, timezone-aware event timestamps, history filters, and the factual visit-summary response; `pet.py` defines pet profile create/read schemas. Keep transport-independent validation here so services do not need to import from route modules.
