"""The WorkForce binder: one manual, one section per part of the company.

Code owns the look (layout, fonts, badgers, PDF) and decides which sections are out of
date. The Archivist only fills in each section's file, and code checks it against the
rules in ``manual/RULES.md`` before it is accepted.
"""
