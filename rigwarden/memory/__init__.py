"""Radio memory programming: back up, edit and write the channel memories of radios
that have a programming (clone) cable but no live control.

A radio is described by a definition file (``rigwarden/radios/*.json``, plus any
``radio_dir`` in the station config): where its channels sit in the memory image
and how each field is stored. The clone protocols are code
(``rigwarden.memory.protocols``); one protocol serves many radios.
"""
