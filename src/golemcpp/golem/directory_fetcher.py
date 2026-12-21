"""
A source obtained by copying it, since there is no remote to track.

A copy has no revision, so `tree_digest` is what describes the copy's content and what
tells whether the origin's content changed since the last copy.

Copying only belongs to the resolve step, because it requires to read the origin.
Which means that a build that finds a dirtied copy refuses to work with it.
"""

import os
import shutil

from golemcpp.golem import tree_digest
from golemcpp.golem.directory_origin_record import DirectoryOriginRecord
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.fetcher import Fetcher


def was_dirtied(directory: str, record=None) -> bool:
    """
    Whether anything changed in a copy since it was written.
    """
    if record is None:
        record = DirectoryOriginRecord.read(directory)

    if record is None or not record.copy_stats:
        # Not a copied directory
        return False

    return tree_digest.digest_stats(directory) != record.copy_stats


class DirectoryFetcher(Fetcher):

    def populate(self) -> Fetched:
        return self.copy()

    def refresh(self) -> Fetched:
        """
        Copy the origin again, unless the copy is up-to-date.

        Three scenarios:
        1. the origin's stats haven't changed, so nothing to do
        2. the stats changed and the content did not, so only the record is updated
        3. the content changed, so the tree is copied again

        Remains that:
        - if the origin is gone, the copy is kept in cache
        - if the copy is dirtied, the tree is copied again from the origin
        """
        recorded = DirectoryOriginRecord.read(self.path)
        origin = self.source.locator.get_local_path()

        if not origin or not os.path.isdir(origin):
            # If the origin is gone, the copy in cache is kept.
            print("Origin {} is gone, keeping the copy in {}".format(origin, self.path))
            return Fetched(content=recorded.origin_content if recorded else "")

        if recorded is None or was_dirtied(self.path, recorded):
            # No record or a previous build likely left something in the copy.
            return self.copy()

        origin_stats = tree_digest.digest_stats(origin)
        if recorded.origin_stats == origin_stats:
            return Fetched(content=recorded.origin_content)

        origin_content = tree_digest.digest_content(origin)
        if recorded.origin_content == origin_content:
            copy_stats = tree_digest.digest_stats(self.path)
            self.record(origin_stats, origin_content, copy_stats)
            return Fetched(content=origin_content)

        return self.copy(origin_stats=origin_stats, origin_content=origin_content)

    def copy(self, origin_stats="", origin_content="") -> Fetched:
        print("Copying directory {} into {}".format(self.source.locator, self.path))
        local_path = self.local_path

        # Digest the origin's content first!
        #
        # Because doing it after the copy would record digests of the origin that may
        # not correspond to the effective copy's content. So, doing it after would
        # prevent from detecting that the origin was tampered during the copy, because
        # change detection relies on these digests.

        origin_stats = origin_stats or tree_digest.digest_stats(local_path)
        origin_content = origin_content or tree_digest.digest_content(local_path)

        # Remove any precious copy.

        if os.path.isdir(self.path):
            shutil.rmtree(self.path)

        # Do the copy.

        shutil.copytree(local_path, self.path, dirs_exist_ok=True, symlinks=True)

        # Digest the copy's content.

        copy_stats = tree_digest.digest_stats(self.path)

        # Record

        self.record(origin_stats, origin_content, copy_stats)

        return Fetched(content=origin_content)

    def record(self, origin_stats, origin_content, copy_stats) -> None:
        """
        Record what the copy is about.
        """
        DirectoryOriginRecord.create(
            self.source.locator,
            origin_stats=origin_stats,
            origin_content=origin_content,
            copy_stats=copy_stats,
        ).write(self.path)
