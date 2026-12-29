# RealSuccess Event & Community API

Backend API for an events, scheduling, resources, ticketing, and team messaging platform built with Django, Django REST Framework, PostgreSQL, and Docker.

## What's Inside

- **Accounts** (`apps/accounts`): Custom `User`, `OTP`, and `UserProfile`.
- **Events & Stories** (`apps/events`): `Event` management and `EventStory` updates.
- **Schedule & Speakers** (`apps/schedule`): `Speaker`, `Session`, `SessionResource`, and `SessionBookmark`.
- **Tickets & Resources** (`apps/tickets`, `apps/resources`): Event `Ticket` records, downloadable `Resource` items, and `UserResourceDownload` tracking.
- **Announcements & Content** (`apps/announcements`, `apps/content_settings`): `Announcement`, read tracking (`AnnouncementRead`), attachments, `LegalDocument`, and `FAQ`.
- **Team Messaging** (`apps/message_team`): `TeamMember`, `Conversation`, `ChatMessage`, and `CallLog`.

## Project Structure

```text
realsuccess-backend/
├── apps/
│   ├── accounts/          # User, OTP, UserProfile
│   ├── announcements/     # Announcement, reads, attachments
│   ├── content_settings/  # LegalDocument, FAQ
│   ├── core/              # Shared helpers
│   ├── events/            # Event, EventStory
│   ├── message_team/      # TeamMember, Conversation, ChatMessage, CallLog
│   ├── reports/           # Reporting endpoints
│   ├── resources/         # Resource, UserResourceDownload
│   ├── schedule/          # Speaker, Session, SessionResource, Bookmark
│   └── tickets/           # Ticket records
├── config/
└── requirements.txt
```

## Database Design

```mermaid
erDiagram
    User ||--o| UserProfile : "has"
    User ||--o{ OTP : "verifies"
    User ||--o{ AnnouncementRead : "reads"
    Announcement ||--o{ AnnouncementRead : "tracked_by"
    Announcement ||--o{ AnnouncementAttachment : "attaches"

    Event ||--o{ EventStory : "shares"
    Speaker ||--o{ Session : "presents"
    Session ||--o{ SessionResource : "provides"
    Session ||--o{ SessionBookmark : "saved_in"
    User ||--o{ SessionBookmark : "bookmarks"

    Resource ||--o{ UserResourceDownload : "downloaded_in"
    User ||--o{ UserResourceDownload : "downloads"

    Conversation ||--o{ ChatMessage : "contains"
    TeamMember ||--o{ Conversation : "participates"
    TeamMember ||--o{ CallLog : "logs"
```

## Running Locally

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

---

Built by **Md Shamsuzzaman (Rafi)** | [asyncrafi.github.io](https://asyncrafi.github.io/) | [LinkedIn](https://www.linkedin.com/in/asyncrafi)
