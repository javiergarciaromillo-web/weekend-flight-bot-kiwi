from datetime import date
from unittest import TestCase
from unittest.mock import patch,MagicMock
from src import pi_feed as feed

class TestExchange(TestCase):
    today=date(2026,12,23)
    pair=(date(2027,2,4),date(2027,2,7))
    def data(self):
        return {'2027-02-04|AMS|BCN':['Lectura parcial',[[81,'KLM','17:20','19:30',True]]],
                '2027-02-04|RTM|BCN':['Con opciones',[[98,'Transavia','17:00','19:00',True]]*2],
                '2027-02-07|BCN|RTM':['Fuera de horario',[[94,'Transavia','14:35','16:50',False]]],
                '2027-02-07|BCN|AMS':['Con opciones',[[100,'KLM','17:10','19:40',True]]]}
    def test_only_failed(self):
        diag,detail={},{}
        pairs,seen=feed.extract(self.today,[self.pair],{},self.data(),diag,detail)
        self.assertEqual(len(seen),4)
        self.assertEqual(sum(map(len,seen.values())),2)
        with patch.dict('os.environ',{'SERPAPI_KEY':'dummy','KAIROS_REPLAY':'0'}), patch.object(feed,'Batch') as B, patch.object(feed.serp,'request') as req:
            B.return_value.q={}
            req.side_effect=[dict(plan_renewal_date='2027-01-10',plan_monthly_price=0,searches_per_month=250,plan_searches_left=180),
                dict(search_metadata={'status':'Success'},best_flights=[dict(price=112,flights=[dict(flight_number='KL 11',departure_airport=dict(id='AMS',time='2027-02-04 18:00'),arrival_airport=dict(id='BCN',time='2027-02-04 20:10'))])])]
            feed.fill(self.today,pairs,seen,diag,detail,[],{})
            self.assertEqual(req.call_count,2)
            self.assertEqual(req.call_args.kwargs['departure_id'],'AMS')
            self.assertEqual(req.call_args.kwargs['arrival_id'],'BCN')
            B.return_value.debit.assert_called_once()
            self.assertEqual(seen['AMS','BCN',self.pair[0]][0]['price'],112)
            self.assertEqual(diag['BCN','RTM',self.pair[1]],'filtered_empty')
            feed.fill(self.today,pairs,seen,diag,detail,[],{})
            self.assertEqual(req.call_count,2)
    def test_covered(self):
        d={}
        self.assertEqual(feed.extract(self.today,[self.pair],{'weekends':{'2027-02-06':'covered'}},self.data(),d,{}),([],{}))
        self.assertFalse(d)
    def test_replay_no_charge(self):
        d,c={},{}
        p,s=feed.extract(self.today,[self.pair],{},self.data(),d,c)
        with patch.dict('os.environ',{'KAIROS_REPLAY':'1'}), patch.object(feed,'Batch') as B, patch.object(feed.serp,'request') as req:
            feed.fill(self.today,p,s,d,c,[],{})
            B.return_value.debit.assert_not_called()
            req.assert_not_called()
    def test_stale(self):
        with self.assertRaises(ValueError):feed.unpack(self.today,dict(tag=feed.TAG,day='2026-12-22'))
    def test_idempotent(self):
        with patch.dict('os.environ',{'PUENTE_SITE_TOKEN':'fixture'}), patch.object(feed.ops,'local_day',return_value=self.today),patch.object(feed.ops,'read') as r,patch.object(feed.ops,'write') as w:
            state=[None,0]
            r.side_effect=lambda slot:tuple(state)
            w.side_effect=lambda slot,x,v:state.__setitem__(slice(None),[x,v+1])
            feed.publish(self.today,self.data())
            feed.publish(self.today,self.data())
            w.assert_called_once()

    def test_fill_spare_slots(self):
        from src.pi_plan import select
        from src.family import load_plan
        result=select(self.today,[self.pair],load_plan(),[])
        self.assertIn(self.pair,result)
        self.assertEqual(len({(i,d) for p in result for i,d in enumerate(p)}),74)

    def test_no_query_on_filtered(self):
        data=self.data()
        data['2027-02-04|AMS|BCN']=['Fuera de horario',[[88,'KLM','11:30','13:30',False]]]
        d,c={},{}
        p,s=feed.extract(self.today,[self.pair],{},data,d,c)
        with patch.object(feed,'Batch') as b,patch.object(feed.serp,'request') as req:
            feed.fill(self.today,p,s,d,c,[],{})
            b.assert_not_called()
            req.assert_not_called()

    def test_summary_separates_failed_attempt_from_success(self):
        d,c={},{}
        feed.extract(self.today,[self.pair],{},self.data(),d,c)
        k=('AMS','BCN',self.pair[0])
        c[k]['fallback_attempted']=True
        totals=feed.summary(d,c)['total']
        self.assertEqual((totals['legs'],totals['serp_attempts'],totals['pending']),(4,1,1))
        self.assertEqual((totals['google_ok'],totals['google_filtered']),(2,1))
        d[k]='ok'
        c[k]['provider']='SerpApi'
        totals=feed.summary(d,c)['total']
        self.assertEqual((totals['serp_ok'],totals['pending'],totals['google_ok']),(1,0,2))

    def test_amsterdam_completion(self):
        data=self.data()
        data['2027-02-04|RTM|BCN']=['Error de Google',[]]
        data['2027-02-07|BCN|RTM']=['Error de Google',[]]
        d,c={},{}
        p,s=feed.extract(self.today,[self.pair],{},data,d,c)
        with patch.dict('os.environ',{'SERPAPI_KEY':'fixture','KAIROS_REPLAY':'0'}), patch.object(feed,'Batch') as B, patch.object(feed.serp,'request') as req:
            B.return_value.q={}
            req.side_effect=[dict(plan_renewal_date='2027-01-10',plan_monthly_price=0,searches_per_month=250,plan_searches_left=180),RuntimeError('outage')]
            feed.fill(self.today,p,s,d,c,[],{})
            self.assertEqual(req.call_args.kwargs['departure_id'],'AMS')
            self.assertEqual(feed.summary(d,c)['total']['serp_attempts'],1)
            B.return_value.debit.assert_called_once()

    def test_explicit_stop_uses_only_selected_dates(self):
        stopped={k:['Proveedor detenido',[]] for k in self.data()}
        d,c={},{}
        with patch.object(feed,'retrieve',return_value=stopped),patch.object(feed.serp,'collect',return_value=([self.pair],[])) as fallback:
            feed.collect(self.today,[self.pair],{},[],d,c)
            self.assertEqual(fallback.call_args.args[1],[self.pair])
            self.assertTrue(fallback.call_args.kwargs['emergency'])
        with patch.object(feed,'retrieve',side_effect=RuntimeError('stale')),patch.object(feed.serp,'collect') as fallback:
            with self.assertRaises(RuntimeError):feed.collect(self.today,[self.pair],{},[],{}, {})
            fallback.assert_not_called()

    def test_skip_redundant_backup(self):
        data=self.data()
        data['2027-02-04|AMS|BCN']=['Con opciones',[[99,'KLM','17:00','19:00',True]]]
        data['2027-02-04|RTM|BCN']=['Error de Google',[]]
        d,c={},{}
        p,s=feed.extract(self.today,[self.pair],{},data,d,c)
        with patch.dict('os.environ',{'SERPAPI_KEY':'fixture','KAIROS_REPLAY':'0'}),patch.object(feed,'Batch') as b:
            feed.fill(self.today,p,s,d,c,[],{})
            b.assert_not_called()

    def test_schedule_partial_yields_slot_without_adding_requests(self):
        data=self.data()
        data['2027-02-04|AMS|BCN']=['Lectura parcial',[[81,'KLM','11:20','13:30',False]]]
        data['2027-02-07|BCN|RTM']=['Error de Google',[]]
        diag,detail={},{}
        pairs,seen=feed.extract(self.today,[self.pair],{},data,diag,detail)
        self.assertTrue(detail['AMS','BCN',self.pair[0]]['partial_schedule'])
        def decode(payload,t,inbound,stat,info):
            key=('BCN','RTM',t)
            stat[key]='filtered_empty'
            info[key]={'provider':'SerpApi'}
            return []
        with patch.dict('os.environ',{'SERPAPI_KEY':'fixture','KAIROS_REPLAY':'0'}), patch.object(feed,'Batch') as batch, patch.object(feed,'reconcile',return_value={'limit':8}), patch.object(feed.serp,'budget',return_value=8), patch.object(feed.serp,'request',return_value={}) as request, patch.object(feed.serp,'decode',decode):
            feed.fill(self.today,pairs,seen,diag,detail,[],{})
            self.assertEqual(request.call_args.kwargs['arrival_id'],'RTM')
            self.assertEqual(request.call_count,2)  # Account and one search
            batch.return_value.debit.assert_called_once()
            self.assertEqual(feed.summary(diag,detail)['total']['partial_schedule'],1)
