from datetime import date
import unittest,sqlite3,json
from src.fare_review import deals,waiting,FILTER_VERSION

class Review(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.day=date(2026,12,25)
        self.c.executescript('''create table flight_observations(run_date,filter_version,leg_date,origin,destination,airline,departure,arrival,price);
        create table query_observations(run_date,filter_version,leg_date,origin,destination,status);
        create table booking_decisions(run_date,filter_version,outbound,inbound,price,coverage_complete,decision_json);''')
    def test_outliers(self):
        k=('2027-02-04','AMS','BCN','KLM','18:00','20:00')
        for d in range(19,25):
            prefix=(f'2026-12-{d}',FILTER_VERSION,*k[:3])
            self.c.execute("insert into query_observations values(?,?,?,?,?,'ok')",prefix)
            self.c.execute("insert into flight_observations values(?,?,?,?,?,?,?,?,100)",(*prefix,*k[3:]))
        self.assertEqual(len(deals(self.c,self.day,[(*k,70,True)]*3)),1)
        self.assertEqual(len(deals(self.c,self.day,[(*k,30,False)])),1)
        self.assertFalse(deals(self.c,self.day,[(*k,31,False),(*k,71,True)]))
        self.assertFalse(deals(self.c,date(2026,12,23),[(*k,30,False)]))
    def test_wait(self):
        for d,p,ok in [(16,100,1),(17,80,1),(20,110,0),(21,125,1),(24,75,1)]:
            self.c.execute("insert into booking_decisions values(?,?,?,?,?,?,?)",(f'2026-12-{d}',FILTER_VERSION,'2027-02-04','2027-02-07',p,ok,json.dumps(dict(action='ESPERAR CON LÍMITE',review_on='2026-12-20'))))
        self.assertEqual(list(waiting(self.c,self.day).values()),[('2026-12-21',25)])
