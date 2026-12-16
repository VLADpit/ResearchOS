"""User-owned research workspace state.

This module is the home for purely user-specific data (library state such as
favorite / read status, and later tags, collections, notes) that must never
be mixed with the bibliographic provider metadata of the ``papers`` module.
``papers`` stays the immutable source of provider facts; user state lives in
separate tables referencing ``papers.id`` by foreign key.

ResearchOS is a local single-user application: there is no ``users`` table
and no owner column on user-data tables. All user data belongs to the single
local user of the instance. This decision is deliberate (not an omission):
introducing multi-user ownership now would be premature generalisation.
"""
