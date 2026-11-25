"""
ChemSOP - WSU Lab Management System

A web application for chemistry lab SOP version control/approval 
and electronic lab notebook with PIN-based signature authentication.
"""

__author__ = "Demetrios Pagonis"

from importlib.metadata import version, PackageNotFoundError
try:
    __version__ = version("chemsop")
except PackageNotFoundError:
    __version__ = "unknown"


