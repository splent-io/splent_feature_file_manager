"""The file manager as the rest of the product sees it: a person's folder,
opened, and what to tell them when something cannot be done."""

from flask_babel import gettext as _

from splent_io.splent_feature_file_manager import backend


class FileManagerService:
    def place_of(self, user) -> backend.Place:
        return backend.place_of(user)

    def open(self, place: backend.Place):
        return backend.backend_for(place)

    def message(self, code: str, **extra) -> str:
        """The sentence for an error code of files.py, filesd or the backend."""
        if code == "exists" and extra.get("name"):
            return _(
                "There is already something called %(name)s here.", name=extra["name"]
            )
        messages = {
            "bad_name": _("That name cannot be used."),
            "bad_path": _("That path is not valid."),
            "not_found": _("It is not there any more."),
            "not_a_file": _("That is not a file."),
            "exists": _("There is already something with that name here."),
            "full": _("Your storage is full."),
            "denied": _("You are not allowed to do that."),
            "into_itself": _("A folder cannot go inside itself."),
            "binary": _("This file cannot be shown here. Download it."),
            "no_folder": _("Your folder is not ready yet."),
            "unavailable": _(
                "Files are not available right now. Try again in a moment."
            ),
            "bad_offset": _("The upload got out of step."),
            "short": _("The upload was cut off."),
            "too_big": _("That is too much at once."),
            "no_length": _("The upload was cut off."),
        }
        return messages.get(code) or _("Something went wrong.")
