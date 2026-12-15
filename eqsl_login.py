"""Use the official sign-in form once per dialog. Never put a password in a URL or script."""
from urllib.parse import urlencode, urlsplit
import re

from eqsl_archive import allowed


def login_body(page, form, own, password):
    """Only the visible official login form may receive the entered account."""
    action = form.get('action','')
    if not (own and password and allowed(page) and allowed(action)):
        return None
    src,dst = urlsplit(page),urlsplit(action)
    if (src.path.lower()!='/qslcard/login.cfm' or src.hostname!=dst.hostname or
            not re.fullmatch(r'/qslcard/(?:login[a-z0-9_-]*|index)\.cfm',dst.path,re.I) or
            form.get('method')!='post'):
        return None
    user, secret = form['user'], form['secret']
    if (not user or not secret or user.casefold()==secret.casefold() or
            any(k.casefold() in (user.casefold(),secret.casefold()) for k,_ in form['extra'])):
        return None
    return urlencode([(user,own),(secret,password),*form['extra']]).encode('ascii')


# Read only the structure and non-credential fields. Sign-in itself is a native POST.
STATUS_SCRIPT = r"""JSON.stringify((() => {
    if (/\/cookietest\.cfm$/i.test(location.pathname)) return {state:'waiting'};
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility!=='hidden';
    const text = document.body.innerText;
    const own = text.match(/(?:Logged in as|Logged on as|Logged in:|ログイン中[:：])\s*([A-Z0-9/]*\d[A-Z0-9/]+)/i);
    const logout = [...document.links].some(a => /\/logout[^/]*\.cfm$/i.test(a.pathname) ||
        /^(log\s*out|ログアウト)$/i.test(a.innerText.trim())) || /\bLog\s*Out\b|ログアウト/i.test(text);
    const passwords = [...document.querySelectorAll('input[type=password]')].filter(visible);
    if (!passwords.length) {
        if (/not yet logged in|ログインしていません/i.test(text)) return {state:'login'};
        if (own || logout) return {state:'ready', own:own ? own[1].toUpperCase() : ''};
        return {state:'unknown'};
    }
    const pass = passwords[0], f = pass.form;
    if (passwords.length!==1 || !f || !pass.name || pass.disabled || pass.value ||
        !/^\/qslcard\/login\.cfm$/i.test(location.pathname) ||
        document.querySelector('[id*="captcha" i],[class*="captcha" i],iframe[src*="captcha" i]'))
        return {state:'manual'};
    const fields = [...f.elements].filter(el=>!el.disabled);
    const users = fields.filter(el=>el.name && visible(el) && ['text','email'].includes(el.type));
    const send = fields.filter(el=>visible(el) && ['submit','image'].includes(el.type));
    if (users.length!==1 || send.length!==1 || fields.some(el=>el.autocomplete==='one-time-code'))
        return {state:'manual'};
    const button = send[0];
    const method = button.hasAttribute('formmethod') ? button.formMethod : f.method;
    const action = button.hasAttribute('formaction') ? button.formAction : f.action;
    const extra = fields.filter(el=>el.name && (el.type==='hidden' || el.type==='radio' && el.checked))
                        .map(el=>[el.name,el.value]);
    if (button.name && button.type==='submit') extra.push([button.name,button.value]);
    return {state:'form',method,action,extra,user:users[0].name,secret:pass.name};
})())"""
