from playwright.sync_api import sync_playwright
import threading
import pytest

from browser import assessment_ocr, step_exercise
from browser.agent_browser import AgentBrowser


SITE = 'https://study.invalid'
EXERCISE = SITE + '/ai-workspace/lms-graph/10/exercise/20'
FRAME = SITE + '/v2/web/iframe-exercise/10/20'


def test_auto_advance_skips_submitted_and_disagreements(monkeypatch):
    html = """<div class="container-problem"></div><div class="aside-body--progress"></div>
    <div class="student-problem-footer__next">下一题</div>
    <div class="student-problem-footer__action"><button class="student-action-button">提交</button></div>
    <script>
    window.submitted=[];window.visited=[];
    const sent=new Set([1]), body=document.querySelector('.container-problem');
    const button=document.querySelector('button');
    const tabs=[1,2,3,4,5].map(i=>{
        const t=document.createElement('div');t.textContent=i;
        t.onclick=()=>show(i);document.body.appendChild(t);return t;
    });
    function show(i) {
        visited.push(i);
        document.querySelector('.aside-body--progress').innerText=sent.size+'/5 题';
        tabs.forEach((t,j)=>t.className='subject-item J_order'+(j+1===i?' active':'')+(sent.has(j+1)?' primary':''));
        body.innerHTML='<div class="subject-item"><div class="item-type">'+i+'.填空题</div>'+
          '<div class="item-body"><div><span class="xuetangx-com-encrypted-font">乱字乱码</span>'+
          ' System.out.println(i++);<br>String s = "test";<input class="blank-item-dynamic"></div></div></div>';
        button.innerText=sent.has(i)?'已提交':'提交';
        button.onclick=()=>{
          submitted.push([i,document.querySelector('input').value]);
          sent.add(i); show(Math.min(5,i+1));
        };
    }
    show(1);</script>"""
    seen=[]
    def review(items, key, **kwargs):
        assert len(items)==1
        seen.append(items[0]['id'])
        assert all('题干文字 System.out.println(i++);\nString s = "test";【空1】' in q['stem'] for q in items)
        return [dict(id=q['id'],status='withheld' if len(seen) in (2,3) else 'reviewed',answer='ok') for q in items]

    monkeypatch.setattr(step_exercise,'review_questions',review)
    monkeypatch.setattr(assessment_ocr,'recognize',lambda paths:['题干文字']*len(paths))
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge') as edge:
        p=edge.new_page()
        p.route('**/*', lambda r:r.fulfill(content_type='text/html; charset=utf-8',
            body=html if r.request.url==FRAME else f'<iframe src="{FRAME}" width=800 height=600></iframe>'))
        p.goto(EXERCISE)
        a=AgentBrowser(p,SITE,lambda:False)
        assert '乱字乱码' not in str(a.read_assessment_surface())
        result=step_exercise.run_exercise(a,'test','deepseek-flash',lambda _:None,lambda:False)
        assert '本次确认提交 2 题' in result['text'], result
        assert p.frames[-1].evaluate('submitted')==[[2,'ok'],[5,'ok']]
        assert p.frames[-1].evaluate('visited')==[1,2,3,4,5,5]
        assert len(seen)==4
        p.frames[-1].evaluate("show(3);document.querySelector('input').value='已有草稿'")
        result=step_exercise.run_exercise(a,'test','deepseek-flash',lambda _:None,lambda:False)
        assert '草稿' in result['text'] and len(seen)==4
        assert p.frames[-1].locator('input').input_value()=='已有草稿'
        p.frames[-1].locator('button').evaluate("e=>e.innerText='交卷'")
        assert step_exercise.exercise_frame(a) is None
        assert step_exercise.run_exercise(a,'test','deepseek-flash',lambda _:None,lambda:False) is None


@pytest.mark.parametrize('mode', ['auto', 'continue', 'restart', 'edited', 'cancel', 'remount', 'cleared'])
def test_manual_verification_recovery(monkeypatch, mode):
    html = """<div class="aside-body--progress">0/2 题</div>
    <div class="subject-item J_order active">1</div><div class="subject-item J_order">2</div>
    <div class="container-problem"><div class="subject-item">
      <div class="item-type">1.填空题</div><div class="item-body"><div>测试<input class="blank-item-dynamic"></div></div>
    </div></div><div class="student-problem-footer__next">下一题</div>
    <div class="student-problem-footer__action"><button class="student-action-button">提交</button></div>
    <div id="verification" role="dialog" style="display:none">请完成人机验证</div>
    <script>
    window.calls=0;
    const tabs=document.querySelectorAll('.J_order'), btn=document.querySelector('button');
    function advance(){
      tabs[0].className='subject-item J_order primary'; tabs[1].className='subject-item J_order active';
      document.querySelector('.aside-body--progress').innerText='1/2 题';
      document.querySelector('.item-type').innerText='2.填空题';
      document.querySelector('input').value='';
    }
    btn.onclick=()=>{
      if (++calls===1) verification.style.display='block';
      else if (!tabs[0].classList.contains('primary')) advance();
      else btn.innerText='已提交';
    }
    </script>"""
    monkeypatch.setattr(step_exercise,'POLL_MS',30)
    monkeypatch.setattr(step_exercise,'RECEIPT_TIMEOUT',.3)
    monkeypatch.setattr(step_exercise,'HUMAN_TIMEOUT',6)
    reviewed=[]
    def review(items, key, **kwargs):
        reviewed.append(1)
        return [dict(id='1', status='reviewed', answer='ok')]
    monkeypatch.setattr(step_exercise, 'review_questions', review)
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge') as edge:
        page=edge.new_page()
        page.route('**/*',lambda r:r.fulfill(content_type='text/html; charset=utf-8',
            body=html if r.request.url==FRAME else f'<iframe src="{FRAME}" width=800 height=600></iframe>'))
        page.goto(EXERCISE)
        frame=page.frames[1]
        stopped=threading.Event()
        events=[]
        def event(msg):
            events.append(msg)
            if '人机验证' in msg:
                assert frame.evaluate('calls')==1
                if mode=='cancel':
                    stopped.set()
                else:
                    frame.evaluate("""mode=>setTimeout(()=>{
                      verification.style.display='none';
                      if(mode==='auto') advance();
                    },550)""", mode)
        def resume(msg):
            if msg:
                assert frame.evaluate('calls')==1
                signal=threading.Event()
                if mode=='restart':
                    stopped.set()
                elif mode=='edited':
                    frame.locator('input').fill('个人草稿')
                elif mode in ('remount', 'cleared'):
                    frame.locator('input').evaluate("""(el, clear)=>{
                      const control=el.cloneNode();
                      if(clear) control.value='';
                      el.replaceWith(control);
                    }""", mode=='cleared')
                signal.set()
                return signal
        pending={}
        def run():
            a=AgentBrowser(page,SITE,stopped.is_set)
            return step_exercise.run_exercise(a,'test','deepseek-flash',event,stopped.is_set,
                checkpoint=pending,account='test',ask_resume=resume)['text']
        text=run()
        assert any('人机验证' in e for e in events), events
        if mode=='restart':
            assert pending and frame.evaluate('calls')==1
            stopped.clear()
            text=run()
        if mode in ('cancel','edited'):
            assert frame.evaluate('calls')==1 and len(reviewed)==1
            if mode=='edited':
                assert frame.locator('input').input_value()=='个人草稿'
        else:
            assert '本次确认提交 2 题' in text, text
            assert frame.evaluate('calls')==(2 if mode=='auto' else 3)
            assert len(reviewed)==2 and not pending


def test_exercise_ocr_scrolls_nested_frame_and_stitches_above_fixed_footer():
    # Both the WebView and the inner container start horizontally clipped.
    html = """<style>
      *{margin:0} .container-problem{position:relative;width:400px;height:200px;overflow:hidden}
      .el-scrollbar__wrap{overflow:auto;width:440px;height:180px}
      .student-problem-footer{position:absolute;bottom:0;background:red;height:60px;width:440px}
      #stem{width:320px;margin-left:100px;height:360px;
        background:linear-gradient(blue 50%,lime 50%)}
      #option{background:cyan;height:35px;width:320px;margin:5px 0 0 100px}
    </style><div class="container-problem"><div class="el-scrollbar__wrap">
    <div id="stem"></div><div id="option"></div><div style="height:90px"></div>
    </div><div class="student-problem-footer"></div></div>"""
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge') as edge:
        page=edge.new_page(viewport=dict(width=460,height=260))
        page.route('**/*',lambda r:r.fulfill(content_type='text/html; charset=utf-8',
            body=html if r.request.url==FRAME else
            f'<iframe src="{FRAME}" width=400 height=200 style="margin-left:310px;border:0"></iframe>'))
        page.goto(EXERCISE)
        for selector, colors in (('#stem', [(0,0,255)]*180+[(0,255,0)]*180),
                                 ('#option', [(0,255,255)]*35)):
            el=page.frames[1].locator(selector).element_handle()
            with assessment_ocr._render_region(page,el,el.bounding_box(),lambda:False) as image:
                assert image.size == (320,len(colors))
                for x in (0,160,319):
                    assert [image.getpixel((x,y)) for y in range(image.height)] == colors


@pytest.mark.parametrize('third,expected', [('2','2'), ('3',None), (None,None)])
def test_step_dispute_needs_two_matching_valid_answers(monkeypatch, third, expected):
    from core import assessment_model
    items=[dict(id=str(k),kind='single',stem='示例',issues=[],
                options=[dict(id=str(x),text=str(x)) for x in range(1,4)]) for k in (1,2)]
    def solve(batch, key, role, *, model):
        assert model=='deepseek-flash'
        if role=='decider':
            assert [q['id'] for q in batch]==['2']
        return {q['id']:dict(answer='1' if q['id']=='1' else
            {'domain':'1','audit':'2','decider':third}[role],reason='依据') for q in batch}
    monkeypatch.setattr(assessment_model,'_solve_batch',solve)
    events=[]
    results=assessment_model.review_questions(items,'test',on_dispute=lambda:events.append(True))
    assert events==[True]
    assert [r['answer'] for r in results]==['1',expected]
