from fastapi import Response

from app.services.documents import Document


def download(document: Document) -> Response:
    """Send a file with someone's money in it. Nobody may cache it."""
    return Response(
        content=document.content,
        media_type=document.media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{document.filename}"'
            ),
            "Cache-Control": "no-store",
        },
    )
