# MangaTrans Home Dashboard

MangaTrans now opens on a Home dashboard. It includes:

- Create blank, Manga, Webtoon, and Manhua workspaces.
- Open an image folder directly from the Home screen.
- Recent workspace list with search, pin/unpin, and remove actions.
- Workspace language selection and recent-workspace persistence.
- A Home button to return from the existing editor.

The dashboard is part of the existing application. OCR, translation, inpainting, typesetting, page editing, and export remain in the original editor.

Workspace creation uses one backend operation. The HTTP handler also consumes request bodies for unknown routes so an unsupported POST cannot corrupt the next keep-alive request.
