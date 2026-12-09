# -*- coding: utf-8 -*-
from .figures import parse_document as parse_figures
from .profile import classify_document, figure_regions, page_profile, profile_document
from .routing import route, stats_of

__all__ = ["profile_document", "page_profile", "classify_document", "figure_regions",
           "parse_figures", "route", "stats_of"]
