import os
import psycopg
from psycopg.rows import dict_row


def connect():
    return psycopg.connect(dbname=os.environ["PGDATABASE"], row_factory=dict_row)
