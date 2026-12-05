"""
A source obtained by copying it, since there is no remote to track.

Nothing distinguishes a fresh copy from a later one. Both replace whatever is
there with what the source holds now.
"""

import os
import shutil

from golemcpp.golem.directory_origin_record import DirectoryOriginRecord
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.fetcher import Fetcher


class DirectoryFetcher(Fetcher):

    def populate(self) -> Fetched:
        return self.copy()

    def refresh(self) -> Fetched:
        return self.copy()

    def copy(self) -> Fetched:
        print("Copying directory {} into {}".format(self.source.locator, self.path))
        local_path = self.local_path

        if os.path.isdir(self.path):
            shutil.rmtree(self.path)
        shutil.copytree(local_path, self.path, dirs_exist_ok=True, symlinks=True)
        DirectoryOriginRecord(self.source.locator).write(self.path)

        # A copied directory has no commit to name.
        return Fetched()
