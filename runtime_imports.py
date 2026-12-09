"""Stdlib modules that runtime-loaded libraries (pywebview/bottle/clr_loader/pythonnet/cffi,
loaded from the managed libs folder at runtime) import dynamically.

PyInstaller only bundles modules that are statically reachable from the entry point, so
downloader.py imports this module to force-bundle them. MODULES is also the cross-platform
list probed by `downloader.py --self-test`.

IMPORTANT: use literal import statements (not a dynamic import loop) so PyInstaller's static
analysis can see them. Platform-specific modules are guarded.
"""

from __future__ import annotations

import sys

# Cross-platform stdlib modules required by the runtime-loaded webview stack.
# (Kept to names importable on both Linux and Windows on Python 3.11+.)
MODULES: list[str] = [
    "_thread",
    "abc",
    "argparse",
    "ast",
    "asyncio",
    "atexit",
    "base64",
    "binascii",
    "bisect",
    "builtins",
    "calendar",
    "codecs",
    "collections",
    "collections.abc",
    "concurrent",
    "concurrent.futures",
    "configparser",
    "contextlib",
    "contextvars",
    "copy",
    "copyreg",
    "csv",
    "ctypes",
    "ctypes.util",
    "dataclasses",
    "datetime",
    "decimal",
    "difflib",
    "dis",
    "email",
    "email.message",
    "email.parser",
    "email.policy",
    "encodings",
    "encodings.idna",
    "encodings.utf_8",
    "enum",
    "errno",
    "fnmatch",
    "functools",
    "gc",
    "getpass",
    "gettext",
    "glob",
    "gzip",
    "hashlib",
    "heapq",
    "hmac",
    "html",
    "html.entities",
    "html.parser",
    "http",
    "http.client",
    "http.cookiejar",
    "http.cookies",
    "http.server",
    "importlib",
    "importlib.abc",
    "importlib.machinery",
    "importlib.metadata",
    "importlib.util",
    "inspect",
    "io",
    "ipaddress",
    "itertools",
    "json",
    "keyword",
    "linecache",
    "locale",
    "logging",
    "logging.handlers",
    "marshal",
    "math",
    "mimetypes",
    "numbers",
    "opcode",
    "operator",
    "os",
    "pathlib",
    "pickle",
    "pkgutil",
    "platform",
    "posixpath",
    "pprint",
    "queue",
    "quopri",
    "random",
    "re",
    "reprlib",
    "secrets",
    "select",
    "selectors",
    "shlex",
    "shutil",
    "signal",
    "socket",
    "socketserver",
    "ssl",
    "stat",
    "string",
    "struct",
    "subprocess",
    "sysconfig",
    "tempfile",
    "textwrap",
    "threading",
    "time",
    "token",
    "tokenize",
    "traceback",
    "types",
    "typing",
    "unicodedata",
    "urllib",
    "urllib.error",
    "urllib.parse",
    "urllib.request",
    "uuid",
    "warnings",
    "weakref",
    "webbrowser",
    "wsgiref",
    "wsgiref.handlers",
    "wsgiref.headers",
    "wsgiref.simple_server",
    "wsgiref.util",
    "xml",
    "xml.etree",
    "xml.etree.ElementTree",
    "zipfile",
    "zipimport",
    "zlib",
]

# --- literal imports for PyInstaller static analysis (cross-platform) ---
import _thread  # noqa: F401
import abc  # noqa: F401
import argparse  # noqa: F401
import ast  # noqa: F401
import asyncio  # noqa: F401
import atexit  # noqa: F401
import base64  # noqa: F401
import binascii  # noqa: F401
import bisect  # noqa: F401
import builtins  # noqa: F401
import calendar  # noqa: F401
import codecs  # noqa: F401
import collections  # noqa: F401
import collections.abc  # noqa: F401
import concurrent  # noqa: F401
import concurrent.futures  # noqa: F401
import configparser  # noqa: F401
import contextlib  # noqa: F401
import contextvars  # noqa: F401
import copy  # noqa: F401
import copyreg  # noqa: F401
import csv  # noqa: F401
import ctypes  # noqa: F401
import ctypes.util  # noqa: F401
import dataclasses  # noqa: F401
import datetime  # noqa: F401
import decimal  # noqa: F401
import difflib  # noqa: F401
import dis  # noqa: F401
import email  # noqa: F401
import email.message  # noqa: F401
import email.parser  # noqa: F401
import email.policy  # noqa: F401
import encodings  # noqa: F401
import encodings.idna  # noqa: F401
import encodings.utf_8  # noqa: F401
import enum  # noqa: F401
import errno  # noqa: F401
import fnmatch  # noqa: F401
import functools  # noqa: F401
import gc  # noqa: F401
import getpass  # noqa: F401
import gettext  # noqa: F401
import glob  # noqa: F401
import gzip  # noqa: F401
import hashlib  # noqa: F401
import heapq  # noqa: F401
import hmac  # noqa: F401
import html  # noqa: F401
import html.entities  # noqa: F401
import html.parser  # noqa: F401
import http  # noqa: F401
import http.client  # noqa: F401
import http.cookiejar  # noqa: F401
import http.cookies  # noqa: F401
import http.server  # noqa: F401
import importlib  # noqa: F401
import importlib.abc  # noqa: F401
import importlib.machinery  # noqa: F401
import importlib.metadata  # noqa: F401
import importlib.util  # noqa: F401
import inspect  # noqa: F401
import io  # noqa: F401
import ipaddress  # noqa: F401
import itertools  # noqa: F401
import json  # noqa: F401
import keyword  # noqa: F401
import linecache  # noqa: F401
import locale  # noqa: F401
import logging  # noqa: F401
import logging.handlers  # noqa: F401
import marshal  # noqa: F401
import math  # noqa: F401
import mimetypes  # noqa: F401
import numbers  # noqa: F401
import opcode  # noqa: F401
import operator  # noqa: F401
import os  # noqa: F401
import pathlib  # noqa: F401
import pickle  # noqa: F401
import pkgutil  # noqa: F401
import platform  # noqa: F401
import posixpath  # noqa: F401
import pprint  # noqa: F401
import queue  # noqa: F401
import quopri  # noqa: F401
import random  # noqa: F401
import re  # noqa: F401
import reprlib  # noqa: F401
import secrets  # noqa: F401
import select  # noqa: F401
import selectors  # noqa: F401
import shlex  # noqa: F401
import shutil  # noqa: F401
import signal  # noqa: F401
import socket  # noqa: F401
import socketserver  # noqa: F401
import ssl  # noqa: F401
import stat  # noqa: F401
import string  # noqa: F401
import struct  # noqa: F401
import subprocess  # noqa: F401
import sysconfig  # noqa: F401
import tempfile  # noqa: F401
import textwrap  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import token  # noqa: F401
import tokenize  # noqa: F401
import traceback  # noqa: F401
import types  # noqa: F401
import typing  # noqa: F401
import unicodedata  # noqa: F401
import urllib  # noqa: F401
import urllib.error  # noqa: F401
import urllib.parse  # noqa: F401
import urllib.request  # noqa: F401
import uuid  # noqa: F401
import warnings  # noqa: F401
import weakref  # noqa: F401
import webbrowser  # noqa: F401
import wsgiref  # noqa: F401
import wsgiref.handlers  # noqa: F401
import wsgiref.headers  # noqa: F401
import wsgiref.simple_server  # noqa: F401
import wsgiref.util  # noqa: F401
import xml  # noqa: F401
import xml.etree  # noqa: F401
import xml.etree.ElementTree  # noqa: F401
import zipfile  # noqa: F401
import zipimport  # noqa: F401
import zlib  # noqa: F401

# --- platform-specific literal imports (guarded so this file imports on Linux) ---
if sys.platform == "win32":
    import ctypes.wintypes  # noqa: F401
    import msvcrt  # noqa: F401
    import winreg  # noqa: F401
    import _winapi  # noqa: F401
    import nt  # noqa: F401

if sys.platform != "win32":
    import fcntl  # noqa: F401
    import grp  # noqa: F401
    import pwd  # noqa: F401
    import termios  # noqa: F401
