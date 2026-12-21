"""
This module defines the configuration needed for nightly and integration
fetching for each application. This configuration is a base block
for everything done in mozregression since it holds information
about how to get information about builds for a given application.

The public entry point in there is :func:`create_config`, which
creates an returns a fetch configuration. the configuration will
be an instance of :class:`CommonConfig`, possibly using the mixins
:class:`NightlyConfigMixin` and/or :class:`IntegrationConfigMixin`.
<
Example to create a configuration for firefox on linux 64: ::

  fetch_config = create_config('firefox', 'linux', 64)

You can also use the variable *REGISTRY* defined in this module to get a
list of application names that can be used to build a configuration. This is
an instance of :class:`ClassRegistry`. Example: ::

  print REGISTRY.names()
"""

from __future__ import absolute_import

import datetime
import re
from abc import ABCMeta, abstractmethod

from mozlog import get_proxy_logger

from mozregression import branches, errors
from mozregression.class_registry import ClassRegistry
from mozregression.config import ARCHIVE_BASE_URL
from mozregression.dates import to_utc_timestamp
from mozregression.fetch_build_info import ChangesetInfo

LOG = get_proxy_logger(__name__)

# switch from fennec api-11 to api-15 on taskcluster
# appeared on this date for m-c.
TIMESTAMP_FENNEC_API_15 = to_utc_timestamp(datetime.datetime(2016, 1, 29, 0, 30, 13))

# switch from fennec api-15 to api-16 on taskcluster
# appeared on this date for m-c.
TIMESTAMP_FENNEC_API_16 = to_utc_timestamp(datetime.datetime(2017, 8, 29, 18, 28, 36))

# switch from geckoview api-16 to arm
TIMESTAMP_GECKOVIEW_ARM = to_utc_timestamp(datetime.datetime(2021, 6, 5, 3, 56, 19))


def infer_arch_from_bits(bits, processor):
    """
    Infers the processor architecture from the bits argument.

    :param bits: the bits information of the build. Either 32 or 64.
    :param processor: the architecture of the build.
    """
    if bits == 64:
        if processor == "aarch64":
            return processor
        else:
            return "x86_64"
    else:
        return "x86"


def get_build_regex(
    name, os, bits, processor, platprefix=r".*", platsuffix="", with_ext=True, arch=None
):
    """
    Returns a string regexp that can match a build filename.

    :param name: must be the beginning of the filename to match
    :param os: the os, as returned by mozinfo.os
    :param bits: the bits information of the build. Either 32 or 64.
    :param processor: the architecture of the build. Only one that alters
                      results is aarch64.
    :param platprefix: optional prefix before the platform
    :param platsuffix: optional suffix after the platform
    :param with_ext: if True, the build extension will be appended (either
                     .zip, .tar.bz2 or .dmg depending on the os).
    :param arch: optional arch, either x86, x86_64, aarch64. Inferred from bits if not given.
    """
    if arch is None:
        arch = infer_arch_from_bits(bits, processor)

    if os == "win":
        ext = r"\.zip"
        if arch == "aarch64":
            platform = r"win64-aarch64"
        elif arch == "x86_64":
            platform = r"win64(-x86_64)?"
        else:
            platform = r"win32"
    elif os == "linux":
        ext = r"\.tar.(bz2|xz)"
        if arch == "aarch64":
            platform = r"linux-aarch64"
        elif arch == "x86_64":
            platform = r"linux-x86_64"
        else:
            platform = r"linux-i686"
    elif os == "mac":
        platform, ext = r"mac.*", r"\.dmg"
    else:
        raise errors.MozRegressionError(
            "mozregression supports linux, mac and windows but your" " os is reported as '%s'." % os
        )

    # New taskcluster builds now just name the binary archive 'target', so
    # that is added as one possibility in the regex.
    regex = "(target|%s%s%s%s)" % (name, platprefix, platform, platsuffix)
    if with_ext:
        return "%s%s" % (regex, ext)
    else:
        return regex


class CommonConfig(object):
    """
    Define the configuration for both nightly and integration fetching.
    """

    BUILD_TYPES = ("opt",)  # only opt allowed by default
    BUILD_TYPE_FALLBACKS = {}
    app_name = None

    def __init__(self, os, bits, processor, arch):
        self.os = os
        self.bits = bits
        self.processor = processor
        self.set_arch(arch)
        self.repo = None
        self.set_build_type(self.BUILD_TYPES[0])
        self._used_build_index = 0

    @property
    def build_type(self):
        """
        Returns the currently selected build type, which can change if there
        are fallbacks specified.
        """
        return self.build_types[self._used_build_index]

    def _inc_used_build(self):
        """
        Increments the index into the build_types indicating the currently
        selected build type.
        """
        self._used_build_index = (
            # Need to be careful not to overflow the list
            (self._used_build_index + 1)
            % len(self.build_types)
        )

    def build_regex(self):
        """
        Returns a string regex that can match a build file on the servers.
        """
        return (
            get_build_regex(self.app_name, self.os, self.bits, self.processor, arch=self.arch) + "$"
        )

    def build_info_regex(self):
        """
        Returns a string regex that can match a build info file (txt)
        on the servers.
        """
        return (
            get_build_regex(
                self.app_name, self.os, self.bits, self.processor, with_ext=False, arch=self.arch
            )
            + r"\.txt$"
        )

    def is_nightly(self):
        """
        Returns True if the configuration can be used for nightly fetching.
        """
        return isinstance(self, NightlyConfigMixin)

    def is_integration(self):
        """
        Returns True if the configuration can be used for integration fetching.
        """
        return isinstance(self, IntegrationConfigMixin)

    def available_bits(self):
        """
        Returns the no. of bits of the OS for which the application should
        run.
        """
        return (32, 64)

    def available_archs(self):
        """
        Returns the available architectures for this application.
        """
        return []

    def set_arch(self, arch):
        """
        Set the target build architecture for the application.
        """
        self.arch = arch

    def available_build_types(self):
        res = []
        for available in self.BUILD_TYPES:
            match = re.match(r"(.+)\[(.+)\]", available)
            if match:
                suffix = "-aarch64" if self.processor == "aarch64" and self.bits == 64 else ""
                available = match.group(1)
                platforms = match.group(2)
                if "{}{}{}".format(self.os, self.bits, suffix) not in platforms.split(","):
                    available = None
            if available:
                res.append(available)
        return res

    def set_build_type(self, build_type):
        """
        Define the build type (opt, debug, asan...).

        :raises: MozRegressionError on error.
        """
        if build_type in self.available_build_types():
            fallbacks = self.BUILD_TYPE_FALLBACKS.get(build_type)
            self.build_types = (build_type,) + fallbacks if fallbacks else (build_type,)
            return
        raise errors.MozRegressionError(
            "Unable to find a suitable build type %r." % str(build_type)
        )

    def set_repo(self, repo):
        """
        Allow to define the repo name.

        If not set or set to None, default repos would be used (see
        :meth:`get_nightly_repo` and :attr:`integration_branch`)
        """
        if repo:
            name = branches.get_name(repo)
            is_esr = name.startswith("esr")
            if not is_esr:
                self.repo = name
            elif self.app_name == "thunderbird":
                self.repo = "comm-" + name
            else:
                # A bare `esr` defaults to the Firefox (`mozilla`) repository.
                self.repo = "mozilla-" + name
        else:
            self.repo = None

    def should_use_archive(self):
        """
        Returns True if we should use the archive as an initial bisection
        method (archive.mozilla.org has a much longer retention period than
        taskcluster).

        Note that this method relies on the repo and build type defined.
        """
        # we can find the asan builds (firefox and jsshell) in archives.m.o
        return not (
            branches.get_category(self.repo) in ("integration", "try", "releases")
            or self.build_type not in ("opt", "asan", "shippable")
        )

    def extra_persist_part(self):
        """
        Allow to add a part in the generated persist file name to distinguish
        different builds that might be produced by a single config. Returns an
        empty string by default.
        """
        return ""


class NightlyConfigMixin(metaclass=ABCMeta):
    """
    Define the nightly-related required configuration to find nightly builds.

    A nightly build url is divided in 2 parts here:

    1. the base part as returned by :meth:`get_nightly_base_url`
    2. the final part, which can be found using :meth:`get_nightly_repo_regex`

    The final part contains a repo name, which is returned by
    :meth:`get_nightly_repo`.

    Note that subclasses must implement :meth:`_get_nightly_repo` to
    provide a default value.
    """

    archive_base_url = ARCHIVE_BASE_URL
    nightly_base_repo_name = "firefox"

    def set_base_url(self, url):
        self.archive_base_url = url.rstrip("/")

    def get_nightly_base_url(self, date):
        """
        Returns the base part of the nightly build url for a given date.
        """
        return "%s/%s/nightly/%04d/%02d/" % (
            self.archive_base_url,
            self.nightly_base_repo_name,
            date.year,
            date.month,
        )

    def get_nightly_info_url(self, url):
        """
        Returns the url for the folder to find the build info .txt
        """
        return url

    def get_nightly_changeset(self, archive_urls):
        """
        Retrieve changeset info for a nightly build based on url.

        There is no universal way to determine changeset of a binary build for
        all the supported products. Subclasses should override with their specific
        approach if possible.
        """
        return ChangesetInfo()

    def get_nightly_repo(self, date):
        """
        Returns the repo name for a given date.
        """
        if isinstance(date, datetime.datetime):
            date = date.date()
        return self.repo or self._get_nightly_repo(date)

    @abstractmethod
    def _get_nightly_repo(self, date):
        """
        Returns a default repo name for a given date.
        """
        raise NotImplementedError

    def get_nightly_repo_regex(self, date):
        """
        Returns a string regex that can match the last folder name for a given
        date.
        """
        return self._get_nightly_repo_regex(date, self.get_nightly_repo(date))

    def _get_nightly_repo_regex(self, date, repo):
        if isinstance(date, datetime.datetime):
            return r"/%04d-%02d-%02d-%02d-%02d-%02d-%s/$" % (
                date.year,
                date.month,
                date.day,
                date.hour,
                date.minute,
                date.second,
                repo,
            )
        return r"/%04d-%02d-%02d-[\d-]+%s/$" % (date.year, date.month, date.day, repo)

    def get_nightly_timestamp_from_url(self, url):
        """
        Extract the build timestamp from a build url.
        """
        matches = re.search(r"/(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})-(.*)/", url)
        return datetime.datetime.strptime(matches.group(1), "%Y-%m-%d-%H-%M-%S")

    def can_go_integration(self):
        """
        Indicate if we can bisect integration from this nightly config.
        """
        return self.is_integration()


class NightlyTxtConfigMixin(NightlyConfigMixin):
    """
    Config mixin to use when a .txt file with changeset/repo info should exist.

    The meth:`get_nightly_info_url` and meth:`build_info_regex` methods of the
    config are used to locate the appropriate build info .txt file.
    """

    def get_nightly_changeset(self, archive_urls):
        return ChangesetInfo.from_nightly_txt(archive_urls)


class NightlyPushlogConfigMixin(NightlyConfigMixin):
    """
    Config mixin when the source of changeset data is the pushlog.

    The meth:`get_nightly_timestamp_from_url` and meth:`get_nightly_repo`
    methods of the config help generate the query.
    """

    def get_nightly_changeset(self, archive_urls):
        return ChangesetInfo.from_pushlog(archive_urls, self)


class FirefoxNightlyConfigMixin(NightlyTxtConfigMixin):
    def _get_nightly_repo(self, date):
        if date < datetime.date(2008, 6, 17):
            return "trunk"
        else:
            return "mozilla-central"


class FirefoxL10nNightlyConfigMixin(NightlyTxtConfigMixin):
    oldest_builds = datetime.date(2015, 10, 19)

    def _get_nightly_repo(self, date):
        if date < self.oldest_builds:
            raise errors.MozRegressionError(
                "firefox-l10n builds not available before {}".format(self.oldest_builds)
            )
        else:
            return "mozilla-central-l10n"

    def get_nightly_info_url(self, url):
        return url.replace("-l10n/", "/")


class ThunderbirdNightlyConfigMixin(NightlyTxtConfigMixin):
    nightly_base_repo_name = "thunderbird"

    def _get_nightly_repo(self, date):
        # sneaking this in here
        if self.os == "win" and date < datetime.date(2010, 3, 18):
            # no .zip package for Windows, can't use the installer
            raise errors.WinTooOldBuildError()

        if date < datetime.date(2008, 7, 26):
            return "trunk"
        elif date < datetime.date(2009, 1, 9):
            return "comm-central"
        elif date < datetime.date(2010, 8, 21):
            return "comm-central-trunk"
        else:
            return "comm-central"


class ThunderbirdL10nNightlyConfigMixin(ThunderbirdNightlyConfigMixin):
    oldest_builds = datetime.date(2015, 10, 8)

    def _get_nightly_repo(self, date):
        if date < self.oldest_builds:
            raise errors.MozRegressionError(
                "thunderbird-l10n builds not available before {}".format(self.oldest_builds)
            )
        return "comm-central-l10n"

    def get_nightly_info_url(self, url):
        return url.replace("-l10n/", "/")


class FennecNightlyConfigMixin(NightlyTxtConfigMixin):
    nightly_base_repo_name = "mobile"

    def _get_nightly_repo(self, date):
        return "mozilla-central"

    def get_nightly_repo_regex(self, date):
        repo = self.get_nightly_repo(date)
        if repo in ("mozilla-central",):
            if date < datetime.date(2014, 12, 6):
                repo += "-android"
            elif date < datetime.date(2014, 12, 13):
                repo += "-android-api-10"
            elif date < datetime.date(2016, 1, 29):
                repo += "-android-api-11"
            elif date < datetime.date(2017, 8, 30):
                repo += "-android-api-15"
            else:
                repo += "-android-api-16"
        return self._get_nightly_repo_regex(date, repo)


class FenixNightlyConfigMixin(NightlyPushlogConfigMixin):
    # https://archive.mozilla.org/pub/fenix/
    nightly_base_repo_name = "fenix"

    def _get_nightly_repo(self, date):
        if date < datetime.date(2023, 2, 13):
            # https://github.com/mozilla-mobile/fenix
            return "fenix"
        if date < datetime.date(2024, 3, 18):
            # https://github.com/mozilla-mobile/firefox-android
            return "firefox-android"
        # https://hg.mozilla.org/mozilla-central/
        return "mozilla-central"

    def get_nightly_repo_regex(self, date):
        # Generated regex matches paths such as:
        #   2022-06-10-17-01-58-fenix-103.0.0-android-x86_64
        #   2025-07-01-09-15-43-fenix-142.0a1-android
        #
        # Note: This scheme was the same regardless of which
        #       repo Fenix source code was in.
        product = self.nightly_base_repo_name
        version = r"[^-]+"
        repo = f"{product}-{version}-android"
        if self.arch:
            repo += f"-{self.arch}"
        return self._get_nightly_repo_regex(date, repo)


class IntegrationConfigMixin(metaclass=ABCMeta):
    """
    Define the integration-related required configuration.
    """

    default_integration_branch = "mozilla-central"
    _tk_credentials = None

    @property
    def integration_branch(self):
        return self.repo or self.default_integration_branch

    def tk_route(self, push):
        """
        Returns the first taskcluster route for a specific changeset
        """
        return next(self.tk_routes(push))

    @abstractmethod
    def tk_routes(self, push):
        """
        Returns a generator of taskcluster routes for a specific changeset.
        """
        raise NotImplementedError

    def integration_persist_part(self):
        """
        Allow to add a part in the generated persist file name to distinguish
        builds. Returns an empty string by default, or 'debug' if build type
        is debug.
        """
        return self.build_type if self.build_type != "opt" else ""

    def tk_needs_auth(self):
        """
        Returns True if we need taskcluster credentials
        """
        return False

    def set_tk_credentials(self, creds):
        """
        Define the credentials required to download private builds on
        TaskCluster.
        """
        self._tk_credentials = creds

    def tk_options(self):
        """
        Returns the takcluster options, including the credentials required to
        download private artifacts.
        """
        tk_options = {"rootUrl": "https://firefox-ci-tc.services.mozilla.com"}
        if self.tk_needs_auth():
            tk_options.update({"credentials": self._tk_credentials})
        return tk_options


def _common_tk_part(integration_conf):
    # private method to avoid copy/paste for building taskcluster route part.
    if integration_conf.os == "linux":
        part = "linux"
        if integration_conf.bits == 64:
            part += str(integration_conf.bits)
    elif integration_conf.os == "mac":
        part = "macosx64"
        if integration_conf.processor == "arm":
            part += "-aarch64"
    else:
        # windows
        part = "{}{}".format(integration_conf.os, integration_conf.bits)
        if integration_conf.processor == "aarch64" and integration_conf.bits == 64:
            part += "-aarch64"
    return part


class FirefoxIntegrationConfigMixin(IntegrationConfigMixin):
    def tk_routes(self, push):
        for build_type in self.build_types:
            yield "gecko.v2.{}{}.revision.{}.firefox.{}-{}".format(
                self.integration_branch,
                ".shippable" if build_type == "shippable" else "",
                push.changeset,
                _common_tk_part(self),
                "opt" if build_type == "shippable" else build_type,
            )
            self._inc_used_build()
        return


class FennecIntegrationConfigMixin(IntegrationConfigMixin):
    tk_name = "android-api-11"

    def tk_routes(self, push):
        tk_name = self.tk_name
        if tk_name == "android-api-11":
            if push.timestamp >= TIMESTAMP_GECKOVIEW_ARM:
                tk_name = "android-arm"
            elif push.timestamp >= TIMESTAMP_FENNEC_API_16:
                tk_name = "android-api-16"
            elif push.timestamp >= TIMESTAMP_FENNEC_API_15:
                tk_name = "android-api-15"
        for build_type in self.build_types:
            yield "gecko.v2.{}{}.revision.{}.mobile.{}-{}".format(
                self.integration_branch,
                ".shippable" if build_type == "shippable" else "",
                push.changeset,
                tk_name,
                "opt" if build_type == "shippable" else build_type,
            )
            self._inc_used_build()
        return


class FenixIntegrationConfigMixin(IntegrationConfigMixin):
    tk_name = "fenix"

    def tk_routes(self, push):
        for build_type in self.build_types:
            yield "gecko.v2.{}.revision.{}.mobile.{}-{}".format(
                self.integration_branch,
                push.changeset,
                self.tk_name,
                build_type,
            )
            self._inc_used_build()
        return


class ThunderbirdIntegrationConfigMixin(IntegrationConfigMixin):
    default_integration_branch = "comm-central"

    def tk_routes(self, push):
        for build_type in self.build_types:
            yield "comm.v2.{}{}.revision.{}.thunderbird.{}-{}".format(
                self.integration_branch,
                (
                    ".shippable"
                    if self.integration_branch != "comm-central"
                    or (self.integration_branch == "comm-central" and build_type == "shippable")
                    else ""
                ),
                push.changeset,
                _common_tk_part(self),
                "opt",
            )
            self._inc_used_build()
        return


# ------------ full config implementations ------------


REGISTRY = ClassRegistry("app_name")


def create_config(name, os, bits, processor, arch=None):
    """
    Create and returns a configuration for the given name.

    :param name: application name, such as 'firefox'
    :param os: os name, e.g 'linux', 'win' or 'mac'
    :param bits: the bit of the os as an int, e.g 32 or 64. Can be None
                 if the bits do not make sense (e.g. fennec)
    :param processor: processor family, e.g 'x86', 'x86_64', 'ppc', 'ppc64' or
                      'aarch64'
    :param arch: architecture of the target build. e.g. From a linux64 machine
                 you can run an ARM GVE build (default) or an x86_64 build,
                 this is controlled by the arch parameter.
    """
    return REGISTRY.get(name)(os, bits, processor, arch)


class L10nMixin:
    def set_lang(self, lang):
        LOG.info("setting lang to {}".format(lang))
        self.lang = lang

    def build_regex(self):
        return (
            get_build_regex(
                self.app_name,
                self.os,
                self.bits,
                self.processor,
                platprefix=r".*\." + self.lang + r"\.",
                arch=self.arch,
            )
            + "$"
        )


@REGISTRY.register("firefox")
class FirefoxConfig(CommonConfig, FirefoxNightlyConfigMixin, FirefoxIntegrationConfigMixin):
    BUILD_TYPES = (
        "shippable",
        "opt",
        "pgo[linux32,linux64,win32,win64]",
        "debug",
        "asan[linux64]",
        "asan-debug[linux64]",
    )
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("opt", "pgo"),
        "opt": ("shippable", "pgo"),
    }

    def build_regex(self):
        return (
            get_build_regex(
                self.app_name,
                self.os,
                self.bits,
                self.processor,
                platsuffix="-asan-reporter" if "asan" in self.build_type else "",
                arch=self.arch,
            )
            + "$"
        )

    def available_bits(self):
        """
        Returns the available bits for this application.
        """
        return ()

    def available_archs(self):
        """
        Returns the available architectures for this application.
        """
        # Firefox on macOS uses universal binaries, so arch selection is not relevant
        if self.os == "mac":
            return []
        return ["x86", "x86_64", "aarch64"]


@REGISTRY.register("firefox-l10n", attr_value="firefox")
class FirefoxL10nConfig(L10nMixin, FirefoxL10nNightlyConfigMixin, CommonConfig):
    def available_bits(self):
        """
        Returns the available bits for this application.
        """
        return ()

    def available_archs(self):
        """
        Returns the available architectures for this application.
        """
        # Firefox-l10n on macOS uses universal binaries, so arch selection is not relevant
        if self.os == "mac":
            return []
        return ["x86", "x86_64", "aarch64"]


@REGISTRY.register("thunderbird")
class ThunderbirdConfig(
    CommonConfig, ThunderbirdNightlyConfigMixin, ThunderbirdIntegrationConfigMixin
):
    BUILD_TYPES = (
        "shippable",
        "opt",
    )
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("opt",),
        "opt": ("shippable",),
    }

    pass


@REGISTRY.register("thunderbird-l10n", attr_value="thunderbird")
class ThunderbirdL10nConfig(L10nMixin, ThunderbirdL10nNightlyConfigMixin, CommonConfig):
    pass


@REGISTRY.register("fennec")
class FennecConfig(CommonConfig, FennecNightlyConfigMixin, FennecIntegrationConfigMixin):
    BUILD_TYPES = ("shippable", "opt", "pgo", "debug")
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("opt", "pgo"),
        "opt": ("shippable", "pgo"),
    }

    def build_regex(self):
        return r"(target|fennec-.*)\.apk"

    def build_info_regex(self):
        return r"(target|fennec-.*)\.txt"

    def available_bits(self):
        return ()


@REGISTRY.register("fenix")
class FenixConfig(CommonConfig, FenixNightlyConfigMixin, FenixIntegrationConfigMixin):
    BUILD_TYPES = ("shippable",)
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("nightly", "nightly-simulation"),
    }

    def build_regex(self):
        return r"(target.{}|fenix-.*)\.apk".format(self.arch)

    def build_info_regex(self):
        return r"(?!)"  # Match nothing

    def available_bits(self):
        return ()

    def available_archs(self):
        return [
            "arm64-v8a",
            "armeabi-v7a",
            "x86",
            "x86_64",
        ]

    def should_use_archive(self):
        return True


@REGISTRY.register("focus")
class FocusConfig(FenixConfig):
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("nightly",),
    }

    def build_regex(self):
        return r"(target.{}|focus-.*)\.apk".format(self.arch)

    # https://archive.mozilla.org/pub/focus/
    nightly_base_repo_name = "focus"

    def _get_nightly_repo(self, date):
        if date < datetime.date(2022, 12, 12):
            # https://github.com/mozilla-mobile/focus-android
            return "focus-android"
        if date < datetime.date(2024, 3, 18):
            # https://github.com/mozilla-mobile/firefox-android
            return "firefox-android"
        # https://hg.mozilla.org/mozilla-central/
        return "mozilla-central"

    # Index: gecko.v2.{repo}.revision.{rev}.mobile.focus-{build_type}
    tk_name = "focus"


@REGISTRY.register("gve")
class GeckoViewExampleConfig(CommonConfig, FennecNightlyConfigMixin, FennecIntegrationConfigMixin):
    BUILD_TYPES = ("shippable", "opt", "debug")
    BUILD_TYPE_FALLBACKS = {
        "shippable": ("opt",),
        "opt": ("shippable",),
    }

    def build_regex(self):
        return r"geckoview_example\.apk"

    def build_info_regex(self):
        return r"(target|fennec-.*)\.txt"

    def available_bits(self):
        return ()

    def available_archs(self):
        return ["arm", "x86_64", "aarch64"]

    def set_arch(self, arch):
        CommonConfig.set_arch(self, arch)
        if arch == "aarch64":
            self.tk_name = "android-aarch64"
        elif arch == "x86_64":
            self.tk_name = "android-x86_64"
        else:
            self.tk_name = "android-api-11"

    def should_use_archive(self):
        # GVE is not on archive.mozilla.org, only on taskcluster
        return False

    def extra_persist_part(self):
        if self.arch is None:
            return "arm"
        else:
            return self.arch


@REGISTRY.register("jsshell", disable_in_gui=True)
class JsShellConfig(FirefoxConfig):
    def build_info_regex(self):
        # the info file is the one for firefox
        return (
            get_build_regex(
                "firefox", self.os, self.bits, self.processor, with_ext=False, arch=self.arch
            )
            + r"\.txt$"
        )

    def build_regex(self):
        arch = self.arch
        if arch is None:
            arch = infer_arch_from_bits(self.bits, self.processor)

        if self.os == "linux":
            if arch == "aarch64":
                part = "linux-aarch64"
            elif arch == "x86_64":
                part = "linux-x86_64"
            else:
                part = "linux-i686"
        elif self.os == "win":
            if arch == "aarch64":
                part = "win64-aarch64"
            elif arch == "x86_64":
                part = "win64(-x86_64)?"
            else:
                part = "win32"
        else:
            part = "mac"
        psuffix = "-asan" if "asan" in self.build_type else ""
        return r"jsshell-%s%s\.zip$" % (part, psuffix)
