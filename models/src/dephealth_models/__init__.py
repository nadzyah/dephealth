"""Fits the two models and writes their output to the serving database.

The features come from the analytical tier, where they are derived, and the
scores go to Postgres, where they are served. Nothing here runs in a request:
a score is read from a table, which is what keeps response time independent of
model complexity.
"""

__version__ = "0.1.0"
