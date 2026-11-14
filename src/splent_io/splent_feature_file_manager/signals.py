"""Whose folder is it, and where.

``file-manager-folder`` is sent with the person (``user``) whenever the file
manager needs their folder. A feature that keeps folders answers with a
dict:

    {"path": "/warehouse/home/ada",   # on the machine filesd runs on
     "uid": 2001,                   # its owner; None if filesd need not switch
     "quota_gb": 100,               # optional, shown with the space used
     "used_gb": 12.5}               # optional; None when it cannot be said

or, while the folder is not there yet, ``{"waiting": "a sentence"}``. A
receiver with nothing to say about this person returns None.

With no answer at all, everyone gets ``FILE_MANAGER_ROOT/<user id>``.
"""

from splent_framework.signals.signal_utils import define_signal

folder_wanted = define_signal("file-manager-folder", "splent_feature_file_manager")
