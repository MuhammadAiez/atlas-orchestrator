"""What is wrong with a job post, what it leaves out, and what to ask.

There are two kinds of signs. A **stop** is something that no employer asks of
an applicant: money, an account to pass money through, parcels to send on, the
code from a bank. The advice of the American, British and Indian authorities
agrees on them. A **look** also stands in honest posts, and is a question more.

Each sign quotes the words that it was found in, so that whoever reads it can
judge it. It is found by its form. Many fakes are copies of an honest advert
with another address under them, and nothing in their words is wrong: without
a sign, a post is not proven.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, NamedTuple

from .jobcheck_text import Hidden, Post, sentences, to_ai, two_scripts

STOP, LOOK = "stop", "look"

FTC = "https://consumer.ftc.gov/articles/job-scams"
FTC_TASKS = "https://consumer.ftc.gov/consumer-alerts/2025/09/how-spot-job-scam"
JOBSAWARE = "https://www.jobsaware.co.uk/"


class Sign(NamedTuple):
    level: str
    name: str               # short, and the same for every post
    title: str
    why: str
    words: str              # quoted from the post


@dataclass
class Checked:
    """All that is said of one post."""

    post: Post
    signs: list[Sign]
    facts: dict[str, str]
    missing: list[str]
    asked: list[str]        # what an applicant has to do, or is not read
    hidden: list[Hidden] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        if any(s.level == STOP for s in self.signs):
            return "stop"
        return "careful" if self.signs or self.hidden else "nothing found"


# -- amounts -------------------------------------------------------------------

_COIN = r"(?:US\$|USD|C\$|CAD|A\$|AUD|S\$|SGD|HK\$|\$|\u20ac|EUR|euros?|" \
        r"\u00a3|GBP|pounds?|\u20b9|INR|Rs\.?|rupees|PHP|\u20b1|USDT|dollars?" \
        r"|PKR|NGN|NG|\u20a6|KES|ZAR|GHS|CHF|SEK|NOK|DKK|PLN|AED|EGP|SAR|BRL|R\$|TK|won" \
        r"|pesos?|baht|reais|dinars?|riyals?|naira|ringgit|RM|yuan)"
#: However it is written, so that a filter does not find it.
_WHATSAPP = r"(?:v?v?w*h?ha+t+a?t?s?[\W_]{0,3}s?[\W_]{0,2}a+p+p?|wass?ap+|" \
            r"wha[\W_]?tsapp)"
_CHATS = rf"(?:{_WHATSAPP}|telegram|kakao ?talk|wechat|viber|line id|" \
         r"google hangouts?|hangouts?)"
_NUMBER = r"\d[\d,.' ]{0,12}\d ?(?:k|K|lakhs?|LPA|L\b)?|\d ?(?:k|K|lakhs?|LPA)?"
AMOUNT = rf"(?:{_COIN} ?(?:{_NUMBER})\+?|(?:{_NUMBER})\+? ?{_COIN}(?!\w))"
_PER = r"(?:(?:/|per |an? |each |every |p\.? ?)(?P<per>hour|hr|h|day|week|wk|" \
       r"month|mo|year|yr|annum|a)\b|(?P<per2>hourly|daily|weekly|monthly|" \
       r"yearly|annually|annual))"
_PAY = re.compile(rf"(?:(?:{_NUMBER}) ?(?:-|\u2013|\u2014|to) ?)?{AMOUNT}(?: ?(?:-|\u2013|\u2014|to|and) ?(?:{AMOUNT}|"
                  rf"{_NUMBER}))?(?:.{{0,14}}?{_PER})?", re.I)
_LPA = re.compile(rf"(?:{_NUMBER})(?: ?(?:-|\u2013|to) ?(?:{_NUMBER}))? ?LPA\b",
                  re.I)




_NOT = re.compile(
    r"\b(?:no|not|never|without|neither|nor|zero|free of|do(?:es)?n'?t|won'?t"
    r"|isn'?t|aren'?t|cannot|can'?t|nobody|avoid|beware|scam(?:mers?)?|fraud"
    r"(?:sters?|ulent)?)\b", re.I)


_IF = re.compile(r"\b(?:if|when|once|should|unless|until|after)\b[^.;]{0,24}$",
                 re.I)


def _denied(sentence: str, start: int) -> bool:
    """Whether the sentence says that it is not so: "we never ask for a
    fee"."""
    before = sentence[max(0, start - 60):start]
    return bool(_NOT.search(before.rpartition(";")[2]))


# -- the signs -----------------------------------------------------------------

_FEE = r"(?:registration|processing|training|onboarding|activation|joining|" \
       r"verification|security|refundable|background[- ]check|starter|" \
       r"placement|certification|enrol?ment|visa|medical|equipment|uniform|" \
       r"software|licen[cs]e|membership|administration|admin|laptop|document)"
_PAYS = r"(?:pay|paying|submit|remit|transfer|deposit|send|top[- ]?up|" \
        r"recharge|invest|purchase|buy)"
_WAGE = r"(?![\d,.]{0,12}\d)(?! ?[-\u2013] ?\d)(?! ?(?:/|per\b|an?\b|each\b|every\b|hourly|daily|weekly|monthly|" \
        r"yearly|annual))"

_RULES: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    (STOP, "pays first", "You are asked to pay",
     "An honest employer pays you, and never the other way round, whatever "
     "the fee is called and even if it is to be given back.", (
         rf"\b{_FEE}(?: \w+)? (?:fees?|deposit|charges?|kit|package|cost|"
         rf"payment)\b.{{0,40}}{AMOUNT}{_WAGE}",
         rf"{AMOUNT}{_WAGE}.{{0,30}}\b{_FEE}(?: \w+)? (?:fees?|deposit|"
         rf"charges?|kit|cost)\b",
         rf"\b(?:registration|activation|joining|starter kit|deposit)\b "
         rf"{AMOUNT}{_WAGE}|{AMOUNT}{_WAGE}.{{0,12}}\b(?:for|as) .{{0,12}}\b(?:"
         rf"activation|registration|joining|verification)\b",
         rf"(?<!we )(?<!we will )(?<!to )\b{_PAYS}\b (?:only |just |a |an |"
         rf"the |us |your )?{AMOUNT}{_WAGE}(?! ?(?:in salary|base))",
         rf"\b(?:must|need(?:s)? to|have to|required to|please|kindly|then)"
         rf" {_PAYS} .{{0,30}}(?:{AMOUNT}|\b{_FEE}(?: \w+)? (?:fees?|deposit|"
         rf"kit|certification))",
         r"\b(?:need|buy|get|purchase) (?:the|a|our) starter kit\b",
         rf"\b(?:pay|deposit|transfer|remit)\b.{{0,60}}\b(?:fee|charge|deposit|"
         rf"cost|amount)s?\b.{{0,20}}{AMOUNT}{_WAGE}",
         r"\b(?:purchase|buy)\b.{0,50}\b(?:from|through) (?:our|the) (?:"
         r"approved |official |certified |company )*vendor\b",
         # Hindi, in Latin letters: only so much, give, do, bring, deposit
         rf"\bsirf {AMOUNT}|{AMOUNT}.{{0,24}}\b(?:dena|karna|bhejo|bhejna|"
         r"lagega|lagenge|lekar|jama|kharid\w*)\b",
         rf"\bpaid (?:pre-joining |mandatory |pre-)?(?:training|certification)"
         rf"\b.{{0,40}}{AMOUNT}",
         r"\bdeposit (?:an? |the )?(?:\w+ )?(?:security|refundable) (?:amount|"
         r"deposit|money)\b|\b(?:staff|company) (?:dress|uniform)\b.{0,60}\b"
         r"payable\b",
         r"\byou (?:will |would )?(?:have|need) to (?:pay|buy|cover) (?:for )?"
         r"(?:your|the) (?:own )?(?:training|background|equipment|starter)",
     )),
    (STOP, "money through you", "Money is to go through your account",
     "This is how stolen money is moved. Whoever lends an account for it is "
     "prosecuted, and has to pay the money back.", (
         r"\b(?:receive|collect|accept|process)\b.{0,50}\b(?:payments?|funds|"
         r"money|remittances|transfers|deposits)\b.{0,50}\b(?:your|personal|"
         r"own)\b.{0,20}\b(?:bank |checking )?accounts?\b",
         r"\b(?:using|through|via|into|to) your (?:own |personal )?(?:bank |"
         r"checking )account\b.{0,60}\b(?:forward|transfer|send|commission)",
         r"\b(?:keep|deduct|retain)\b.{0,20}\d+ ?%.{0,60}\b(?:forward|send|"
         r"transfer|remit)\b",
         r"\b(?:western union|money ?gram)\b",
         r"\bopen\b.{0,30}\b(?:bank )?account\b.{0,40}\bin your (?:own )?name\b",
         r"\b(?:aapke|apne) account (?:mein|me) (?:paise|paisa)\b",
         r"\b(?:payment|funds?|money|transfer|collections?) (?:processing )?"
         r"(?:agent|processor|handler|receiver)s?\b.{0,120}\b(?:your|own|"
         r"personal) (?:bank )?account\b",
     )),
    (STOP, "parcels", "You are to receive parcels and send them on",
     "The goods are bought with stolen cards. The wage does not come, and "
     "your address is what the police finds.", (
         r"\b(?:receive|accept|collect|inspect)\b.{0,40}\b(?:packages|parcels|"
         r"shipments|mail)\b.{0,60}\b(?:home|your address|re-?ship|forward|"
         r"re-?label|re-?pack)",
         r"\b(?:re-?ship|re-?label|re-?pack(?:age)?|forward)(?:ping|ing)?\b"
         r".{0,25}\b(?:packages|parcels|items|goods)\b.{0,50}\b(?:home|"
         r"address(?:es)? (?:we|that)|prepaid)",
     )),
    (STOP, "a cheque", "You are to cash a cheque and pass money on",
     "The cheque is false. Your bank finds that out after weeks and takes "
     "back all of it, also what you have sent on.", (
         r"\b(?:deposit|cash)\b (?:the |a |this |our )?(?:check|cheque)\b",
         r"\b(?:send|mail|issue|e-?mail)\b.{0,20}\b(?:you )?(?:a |an )?(?:e-?)?"
         r"(?:check|cheque)\b.{0,80}\b(?:equipment|office|supplies|laptop|"
         r"purchase|vendor)",
         r"\b(?:check|cheque)\b.{0,60}\bto (?:purchase|buy)\b.{0,40}\b(?:"
         r"equipment|supplies|laptop|software)",
     )),
    (STOP, "clicking for money", "It is paid clicking",
     "At first small sums come in. Then there is a loss that only your own "
     "money can clear, and nothing of it is ever paid out.", (
         r"\b(?:rat(?:e|ing)|lik(?:e|ing)|review(?:ing)?|subscrib\w+|"
         r"optimi[sz]\w+|boost\w*)\b.{0,30}\b(?:hotels?|products?|apps?|"
         r"videos?|channels?|movies?|restaurants?)\b.{0,60}\b(?:earn|paid|"
         rf"commission|per task|each|{AMOUNT})",
         r"\b(?:app|product|merchant|data|hotel) optimi[sz]ation\b.{0,120}\b"
         r"(?:part[- ]time|feedback|paid|earn|commission|tasks?)",
         r"\b(?:combination|combined|lucky|merged) orders?\b|\bnegative "
         r"balance\b.{0,40}\b(?:clear|top|recharge|withdraw)|\bclear\b.{0,20}"
         r"\bnegative balance\b",
         r"\b(?:clear|top[- ]?up|recharge).{0,40}\bbefore (?:you can )?with"
         r"draw",
         r"\bdownload apps\b.{0,60}\b(?:paid|earn)",
         r"\b(?:like|subscribe|follow)\b.{0,60}\b(?:youtube|video|channel|"
         r"page|instagram)\b.{0,80}\b(?:screenshot|earn|paid|reward)|\blike"
         r"d? the video\b.{0,60}\bscreenshot",
         r"\b(?:virtual|fake|four|order) (?:orders?|tasks?)\b.{0,60}\b(?:"
         r"amazon|store|shop|mall|complete|sales)",
         r"\b(?:help|cooperate|collaborat)\w*\b.{0,60}\b(?:merchants|"
         r"youtube\w*|booking platforms?)\b.{0,60}\b(?:popularity|likes|"
         r"optimi[sz]e|exposure|orders)",
         rf"{AMOUNT} ?(?:/ ?|per |for each |for every |each |a )(?:task|review|"
         rf"like|rating|order|video|follow|click)\b",
         r"\b(?:star rating|review) (?:dena|dene|karna)\b",
         rf"\bdeposit {AMOUNT}?\d*.{{0,12}}\bearn\b",
     )),
    (STOP, "an advert on your car", "You are to drive about with an advert",
     "It comes with a cheque, of which you are to pass a part on to whoever "
     "puts the advert on. The cheque is false.", (
         r"\b(?:decal|sticker|wrap|advert(?:isement)?|add?)s?\b.{0,40}\b(?:on "
         r"|to )?(?:your|ur) (?:own )?(?:car|vehicle|truck|bike)s?\b",
     )),
    (STOP, "a secret", "You are asked for a code, a password or your bank",
     "No employer needs these, and with them your account is empty.", (
         r"\b(?:share|send|tell|give|provide|forward|bata|batao|confirm)\b"
         r".{0,40}\b(?:OTP|one[- ]time (?:password|code|pin)|verification code"
         r"|CVV|ATM pin)\b",
         r"\bOTP\b.{0,40}\b(?:share|send|tell|give|bata|batao)",
         r"\b(?:share|send|provide|give|enter|confirm|need)\b.{0,30}\b(?:"
         r"(?:online |net |internet |mobile )?bank(?:ing)?|card) (?:login|"
         r"log-?in|password|username|credentials|pin|banking details)\b",
         r"\b(?:net|online|internet|mobile)[- ]?banking (?:details|id|login)\b"
         r"|\bshare the (?:login|password)\b",
         r"\bkeep (?:your )?(?:net|online|internet) ?banking (?:app )?open\b",
     )),
    (STOP, "your computer", "They want to steer your computer",
     "With such a program they see what you type, and can open your bank.", (
         r"\b(?:install|download|open)\b.{0,30}\b(?:any ?desk|team ?viewer|"
         r"rust ?desk|ultra ?viewer|quick ?support|screen ?connect)\b",
         r"\b(?:any ?desk|team ?viewer)\b.{0,60}\b(?:configure|set ?up|"
         r"connect|access)",
     )),
    (STOP, "gift cards", "You are to buy gift cards",
     "Whoever has the number on a card has the money, and nobody can be found "
     "afterwards.", (
         r"\b(?:buy|purchase|get|send|scratch)\b.{0,40}\b(?:gift|steam|itunes|"
         r"apple|google play|amazon) ?cards?\b",
     )),
    (LOOK, "only a messenger", "It goes on in a messenger",
     "There nobody checks who is writing. Ask for a call, and for an address "
     "at the company.", (
         rf"\b(?:{_CHATS}|signal app|discord)\b(?! code).{{0,50}}\b(?:interview|"
         r"handle|contact|message|text|number|chat|add|link|hr|reply|"
         r"understand|https?:|@)",
         r"\b(?:interview\w*|contact|message|text|reach|chat|ping|write|add|"
         rf"accept|join|set ?up|via|on)\b.{{0,50}}\b(?:{_CHATS}|signal on your"
         r"|WS:|WA job)\b|\bt\.me/|\bwa\.me/",
     )),
    (LOOK, "a free address", "The address is one that anybody can have",
     "A company writes from its own domain. Look the company up yourself and "
     "ask there whether it knows the job.", (
         r"(?<![\w.+-])[\w.+-]{1,64}@(?:gmail|googlemail|yahoo|ymail|outlook|hotmail|live|"
         r"aol|proton(?:mail)?|icloud|mail|gmx|zoho|yandex|rediffmail)\."
         r"(?:com|co\.\w\w|net|org|de|fr|in|me|ru)\b",
     )),
    (LOOK, "chosen already", "You are chosen before anybody spoke to you",
     "A job that you did not apply for, or that is yours without a talk, is "
     "almost never one.", (
         r"\b(?:you (?:have been|are|were|have got)|(?:ur|your) (?:resume|cv|"
         r"profile|application) (?:is|has been|was)) (?:already )?(?:selected|"
         r"short ?listed|chosen|hired|approved)\b",
         r"\b(?:no|without(?: an?)?) (?:interview|phone screen)s?\b(?! fee)",
         r"\b(?:selection ho gaya|direct joining|hired (?:on the spot|"
         r"immediately|instantly|today))\b",
         r"\bfinal selection\b|\bcongratulations\W+you (?:have|are|were)\b",
         r"\b(?:letter (?:for|of) joining|joining letter)\b.{0,40}\b(?:passed|"
         r"ready|issued|download|get|click)",
         r"\b(?:application|resume|cv|c\.v\.?|profile|review|interview)\b"
         r".{0,60}\b(?:has (?:been )?(?:passed|approved)|is (?:selected|"
         r"approved)|has been (?:reviewed|selected|approved) by (?:our|the) "
         r"compan\w+)\b",
         r"\b(?:being|are|we) (?:short-?listed|selected|chose you)\b"
         r"|\bapplication\b.{0,50}\b(?:is|was) (?:successful|approved)\b",
         r"\bdownload (?:your |the )?(?:\w+ )?letter\b",
         r"\b(?:you|u) (?:have )?(?:passed|are noticed|r selected|are selected)"
         r"\b|\bwe have passed your\b|\bmeet all the criteria\b",
     )),
    (LOOK, "out of the blue", "Somebody writes whom you do not know",
     "Whoever really looks for people names the company and the job at once, "
     "and can be called there. If you did not apply, do not answer.", (
         r"\b(?:i am|i'?m|my name is|this is|from)\b.{0,60}\b(?:hr|h\.r\.?|"
         r"human resources?|hiring|project|general|recruit\w+)\b.{0,200}\b(?:"
         r"part[- ]time|work(?:ing)? (?:from |at |on |in )?(?:the )?home|home "
         r"based|online (?:job|work)|a team|any job|flexible roles?)",
         r"\b(?:we|i) (?:found|got|managed to get|have) (?:a copy of )?(?:your"
         r"|ur) (?:resume|cv|contact|number)\b",
         r"\bare you (?:still |currently )?(?:looking|searching|interested in "
         r"looking) for (?:a |an? new )?(?:job|work|employment)\b",
         r"\b(?:urgently|now) (?:recruit\w*|hiring)\b.{0,40}\bpart\b",
         r"\bi have a (?:\w+ ){0,3}job (?:offer )?(?:for you|here)\b"
         r"|\b(?:can|may|could) i (?:share|send|tell|give) (?:you )?(?:more |"
         r"my |the )?(?:details|info|information)",
         r"\b(?:recruiting|hiring) (?:a|new|more) (?:\w+ )?(?:team|part[- ]time"
         r"\w*)\b",
     )),
    (LOOK, "much for little", "Much money for little",
     "Ask what the work is, and why nobody who can do it does it for that.", (
         rf"\b(?:earn|make|get|receive|income|salary|pay|payment|wages?)(?:ing)?s?"
         rf"\b"
         rf".{{0,22}}(?:{AMOUNT}|\d[\d,.-]{{0,12}}).{{0,8}}(?:/ ?|\ba |\bper |\bevery |"
         rf"\bin a )day\b",
         rf"\bearn(?:ing)?s? (?:up to |over |upto |an? extra |extra |between |"
         rf"an average of )?{AMOUNT}(?!.{{0,12}}\b(?:hour|hr|year|month|annum))",
         r"\b(?:daily|per day) (?:income|salary|wages?|pay|earnings?)\b"
         rf"|(?:{AMOUNT}|\d[\d,.]{{0,12}}) ?(?:/|per |a )day\b.{{0,60}}\b(?:easy|"
         r"easily|home|phone|online)",
         rf"\b(?:extra|additional) (?:salary|income) of\b|{AMOUNT} ?(?:/|per |a )"
         rf"day\b.{{0,20}}\bpaid\b",
         r"\b(?:easily|just|only|simply)\b.{0,30}\b(?:earn|make money)\b"
         r"|\bmake money\b.{0,30}\b(?:online|anywhere|home|phone|now)\b"
         r"|\bnewcomers?\b.{0,20}\b(?:get|receive|earn)",
         rf"\b(?:with|using|on|need|only) (?:a|your|the|ur) (?:cell|mobile|"
         rf"smart)? ?(?:cell |mobile )?phone\b.{{0,120}}(?:{AMOUNT}|\bearn|"
         r"\bmoney|part[- ]time)",
         r"\b(?:mystery|secret) shopp(?:er|ing)\b",
         rf"\b(?:only|just|spend)?\b.{{0,8}}\b(?:\d+|few|one|two) (?:minutes|"
         rf"mins|hours?|hrs?)\b.{{0,14}}\b(?:a|per|each|/) ?day\b.{{0,120}}"
         rf"(?:{AMOUNT}|\bcash\b)",
         rf"\bfrom (?:my|your) phone\b.{{0,80}}(?:{AMOUNT}|\bearn)",
         r"\b(?:unlimited|passive|extra|residual|financial) (?:income|earning"
         r"s?|freedom)(?: potential)?\b",
         r"\b(?:get|make) (?:biggest |quick |fast |easy |big )(?:cash|money)\b",
         r"\b(?:typing|data[- ]entry|copy[- ]paste) (?:job|work)\b.{0,80}"
         rf"{AMOUNT}|\b1 page = ",
     )),
    (LOOK, "in a hurry", "You are to hurry",
     "Hurry keeps people from asking. A real job is still there tomorrow.", (
         r"\b(?:pay|reply|respond|confirm|register|join|accept|submit|"
         r"activation)\b.{0,60}\bwithin \d+ ?(?:hrs?|hours?|minutes|mins)\b",
         r"\b(?:only|just|last|limited|few) (?:\d+ |a few )?(?:seats?|slots?|"
         r"positions?|spots?|vacanc(?:y|ies))\b(?: \w+){0,3}",
         r"\b(?:seats?|slots?|offer) (?:\w+ ){0,4}(?:close|expire|end)s?\b"
         r"|\bkal tak\b|\bact (?:now|fast)\b|\burgent(?:ly)? (?:requirement|"
         r"recruit\w*|hiring|need)",
     )),
    (LOOK, "work for nothing", "You are to work before you are paid",
     "A task of an hour or two is usual. Ask what more would be paid, and say "
     "that it stays yours until then.", (
         r"\bunpaid (?:\w+ )?(?:assignment|test|trial|task|project|code|"
         r"submission|work|period|training)\b",
         r"\b(?:this|it|task|test|assignment) is (?:standard |strictly )?unpaid"
         r"\b|\b(?:articles?|designs?|pages?|videos?)\b.{0,60}\bas a \W?(?:free "
         r")?(?:trial|test|sample)\b",
         r"\b(?:selection|assessment|interview|test) (?:task|project|"
         r"assignment)\b.{0,60}\b(?:complete|entire|full|whole|our)\b",
         r"\b(?:free|no pay|without pay) (?:trial (?:shift|day|week|work"
         r")|for the first)\b",
     )),
    (LOOK, "your papers", "Your papers are wanted early",
     "With a passport, a tax number and a bank account somebody can be you. "
     "Give them after a contract, and not by mail.", (
         r"\b(?:send|share|submit|provide|upload|attach|email)\b.{0,50}\b"
         r"(?:SSN|social security|passport|aadhaa?r|PAN card|PAN\b|driver'?s? "
         r"licen[cs]e|national id|ID card|bank (?:account|details)|UPI)\b",
         r"\b(?:front and back)\b.{0,40}\b(?:id|licen[cs]e|card)\b",
     )),
    (LOOK, "paid in crypto", "It pays in a cryptocurrency",
     "Such a payment cannot be fetched back, and proves no wage to anybody.", (
         r"\b(?:paid|pay|payment|salary|wages?|payouts?)\b.{0,30}\b(?:USDT|"
         r"crypto\w*|bitcoin|BTC|ethereum|binance)\b",
         r"\b(?:binance|coinbase) (?:account|wallet)\b",
     )),
    (LOOK, "selling to friends", "It lives from those whom you bring in",
     "If more is earned with new members than with customers, it is a "
     "pyramid.", (
         r"\b(?:be|become) your own boss\b",
         r"\bbuild(?:ing)? (?:(?:a|your|my) (?:own )?(?:downline|team of young)"
         r"|your own (?:team|network))\b|\bdownline\b|\bnetwork marketing\b",
     )),
    (LOOK, "a promise", "It promises what nobody can",
     "Nobody can promise that you will be taken, or what you will earn.", (
         r"\b(?:guaranteed?|assured|100 ?%) (?:job|placement|income|interview"
         r"|selection|salary|earnings?|visa|refund(?:able)?)(?: calls?)?\b",
     )),
    (LOOK, "no contract", "There is to be no contract",
     "Then nothing says what you are owed. Ask for it in writing.", (
         r"\b(?:no|without(?: an?)?) (?:contract|paperwork|agreement|"
         r"questions asked)\b",
     )),
    (LOOK, "nobody named", "The employer is not named",
     "Ask who it is before you send anything about yourself.", (
         r"\b(?:company )?name (?:is )?(?:confidential|withheld|undisclosed|"
         r"will be (?:disclosed|shared))\b",
         r"\bcompany (?:name|details?|info\w*)\b.{0,30}\b(?:after|later|once)\b"
         r"|\bcompany ka naam\b",
         r"\breputed (?:hr )?(?:firm|company|mnc|organi[sz]ation)\b",
     )),
    (LOOK, "a short link", "The link hides where it leads",
     "Do not follow it. Look for the job on the company's own page.", (
         r"\b(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy|"
         r"shorturl\.at|rebrand\.ly)/\w+|\[shortened link\]",
     )),
)
_COMPILED = tuple((level, name, title, why, tuple(
    re.compile(p, re.I) for p in forms))
    for level, name, title, why, forms in _RULES)

#: These are a sign as they stand. A "no" before the others turns them round.
_AS_IT_STANDS = {"chosen already", "no contract", "in a hurry",
                 "much for little", "out of the blue", "only a messenger",
                 "nobody named", "a short link", "selling to friends"}


def _quoted(sentence: str, start: int, end: int, most: int = 170) -> str:
    """The sentence, or as much of it as holds the words."""
    if len(sentence) <= most:
        return sentence
    begin = max(0, min(start - 30, len(sentence) - most))
    begin = sentence.rfind(" ", 0, begin + 1) + 1
    part = sentence[begin:max(end, begin + most)]
    return ("... " if begin else "") + part + (
        " ..." if begin + len(part) < len(sentence) else "")


def signs_of(post: Post) -> list[Sign]:
    found: dict[str, Sign] = {}
    pieces = sentences(post.text)
    # what is asked for is often said in the next sentence
    for piece in pieces:
        for level, name, title, why, forms in _COMPILED:
            if name in found:
                continue
            for form in forms:
                hit = next((m for m in form.finditer(piece)
                            if name in _AS_IT_STANDS and not (
                                name == "chosen already"
                                and _IF.search(piece[:m.start()]))
                            or name not in _AS_IT_STANDS and not _denied(piece, m.start())), None)
                if hit:
                    found[name] = Sign(level, name, title, why, _quoted(
                        piece, hit.start(), hit.end()))
                    break
    signs = [found[r[1]] for r in _RULES if r[1] in found]
    return signs + _of_addresses(post) + _of_letters(post)


def _domain(text: str) -> str:
    found = re.search(r"@([\w.-]+)|(?:https?://)?([\w-]+(?:\.[\w-]+)+)", text)
    name = (found[1] or found[2]).lower().strip(".") if found else ""
    return ".".join(name.split(".")[-2:]) if name.count(".") else ""


def _of_addresses(post: Post) -> list[Sign]:
    signs = []
    if post.answer_to and _domain(post.answer_to) != _domain(post.sender):
        signs.append(Sign(
            LOOK, "another address", "Your answer goes to somebody else",
            "It was sent from one address, and an answer goes to another. That "
            "is how a well-known name is borrowed.",
            f"from {post.sender}, answers to {post.answer_to}"))
    for words, where in post.links:
        said = _domain(words) if re.search(r"\w\.\w\w", words) else ""
        if said and _domain(where) and said != _domain(where):
            signs.append(Sign(
                STOP, "a false link", "A link leads elsewhere than it says",
                "Nobody does that by mistake. Do not follow it.",
                f"{words} leads to {where[:80]}"))
            break
    return signs


def _of_letters(post: Post) -> list[Sign]:
    odd = two_scripts(f"{post.sender} {post.text}")
    spelled = re.findall(r"\b(?:h0me|j0b|w0rk|applicati0n|J\.O\.B|0nline|"
                         r"c0mpany|m0ney|am[a4]z0n|p[a4]yp[a4]1)\b", post.text,
                         re.I)
    if spelled and not odd:
        return [Sign(
            LOOK, "false letters", "Words are spelled to slip past a filter",
            "Nobody writes so by mistake. It keeps the message from being "
            "sorted out.", ", ".join(dict.fromkeys(spelled)))]
    return [Sign(
        STOP, "false letters", "A name is written with false letters",
        "One of the letters is from another alphabet and only looks the same, "
        "so that no search and no filter finds the name.",
        ", ".join(odd[:4]))] if odd else []


# -- what it says, and what not ------------------------------------------------

def _first(pattern: str, text: str, flags: int = re.I) -> str:
    found = re.search(pattern, text, flags)
    if not found:
        return ""
    return " ".join(next((g for g in found.groups() if g), found.group()
                         ).split()).strip(" ,:;-(")[:90]


def pay_of(text: str) -> str:
    """What it pays, in its own words: the first amount that is a wage."""
    for sentence in sentences(text):
        if found := _LPA.search(sentence):
            return found.group().strip()
        for found in _PAY.finditer(sentence):
            before = sentence[max(0, found.start() - 40):found.start()]
            about = re.search(r"\b(?:salary|pay|pays|paid|rate|compensation|"
                              r"wage|budget|ctc|stipend|remuneration|earn|"
                              r"offer(?:ing)?|range|from)\b", before, re.I)
            if (found["per"] or found["per2"] or about) and not re.search(
                    r"\b(?:fee|deposit|raised|revenue|funding|clients?|"
                    r"top[- ]up|sales|worth|budgets? of|portfolio|401)\b",
                    before, re.I):
                return found.group().strip()
    return ""


_NAME = r"[A-Z][\w&'-]*(?:\.\w+)?(?: (?:[A-Z][\w&'-]*|of|and|&)){0,4}"
_NO_NAME = {"This", "It", "The", "Our", "We", "You", "Your", "He", "She", "They",
            "That", "There", "What", "Who", "Job", "Position", "Candidate",
            "Candidates", "Applicants", "Applicant", "Salary", "Remote", "Us",
            "Role", "Experience", "Work", "As", "If", "In", "Here", "These",
            "Location", "Please", "A", "An", "Must", "Company", "Employer",
            "My", "I", "All", "Each", "Training", "English", "Knowledge"}


def _employer(text: str) -> str:
    """The name of the company, where the form of the sentence says that it is
    one. A guess would be worse than nothing."""
    for form in (r"(?:Company|Employer|Organi[sz]ation)(?: name)? ?: ?([^\n.]"
                 r"{2,60})", rf"^About (?:us:? )?({_NAME})\s*:?$",
                 rf"\b(?:[Ww]ork(?:ing)? (?:at|for)|[Hh]iring (?:at|for)|[Hh]ere"
                 rf" at|[Tt]eam at|[Ww]e at|[Jj]oin|[Ww]elcome to) ({_NAME})",
                 rf"(?:^|[.!?] ?)({_NAME}) (?:is|are) (?:a|an|the|one of|looking"
                 rf"|seeking|hiring|currently|now)\b",
                 rf"\b({_NAME},? (?:Inc|Ltd|LLC|GmbH|Corp|Limited|Pvt|PLC|B\.V)"
                 rf")\b"):
        for found in re.finditer(form, text, re.M):
            name = " ".join(found[1].split()).strip(" .,:")
            if name and name.split()[0] not in _NO_NAME:
                return name[:60]
    return ""


FACTS: tuple[tuple[str, Callable[[str], str]], ...] = (
    ("pay", pay_of),
    ("where", lambda t: _first(
        r"\b(?:remote|work from home|WFH)\b[^.\n]{0,40}?((?:\bin |\bwithin |\b"
        r"from |\(|- ?|, ?|: ?)(?:the )?(?:US|U\.S\.A?|USA|UK|EU|EMEA|APAC|"
        r"LATAM|Europe|Canada|India|Germany|North America|worldwide|anywhere|"
        r"global(?:ly)?|United \w+)\b[^.\n]{0,20})"
        r"|\b((?:US|UK|EU|EMEA|Europe|Canada|India)[- ](?:only|based))\b"
        r"|\b((?:worldwide|work from anywhere|anywhere in the \w+))\b"
        r"|\blocation ?: ?([^.\n]{2,50})|\b(?:based|located) in "
        r"((?-i:[A-Z])[^.\n]{2,40})", t)),
    ("hours", lambda t: _first(
        r"\b(\d+(?: ?(?:-|\u2013|to) ?\d+)? ?(?:\+ ?)?(?:hours?|hrs?)[ /]*(?:a|"
        r"per)? ?(?:week|wk|day))\b|\b(full[- ]time|part[- ]time)\b"
        r"|\b(\d+ hours? overlap[^.\n]{0,30})", t)),
    ("time zone", lambda t: _first(
        r"\b((?:UTC|GMT) ?[+\u2212-]? ?\d*(?:[^.\n]{0,12}\d)?)\b|\b((?:[ECMP][SD]"
        r"?T|CET|CEST|IST|BST)(?: (?:hours|time|time ?zone|working hours))?)\b"
        r"|\b((?:\w+ )?time ?zones?[^.\n]{0,30})", t, 0)),
    ("contract", lambda t: _first(
        r"\b(contract(?:or)?(?: position| role| basis| to hire)?|freelance|"
        r"permanent|employee|fixed[- ]term|internship|temporary|1099|W-?2|"
        r"\d+[- ]months?(?: contract)?)\b", t)),
    ("employer", lambda t: _employer(t)),
    ("how to apply", lambda t: _first(
        r"\b((?:apply|send|submit|email|e-mail|dm|contact)\b[^\n]{0,30}(?:@|"
        r"https?:|www\.|link|resume|cv|portfolio|page|website|below|here|"
        r"directly|online)[^\s,;]*)|(?<![\w.+-])([\w.+-]{1,64}@[\w-]{1,64}\.[\w.]{2,64})", t)),
)

#: What to ask for what is not said.
QUESTIONS = {
    "pay": "What does it pay, in which currency, and how often?",
    "where": "From which countries can I do this work?",
    "hours": "How many hours a week is it?",
    "time zone": "At which hours do I have to be there, and in which time "
                 "zone?",
    "contract": "Would I be an employee or work on a contract, and who signs "
                "it?",
    "employer": "Which company is this, and where can I read about it?",
    "how to apply": "What are the steps until a decision, and whom will I "
                    "talk to?",
}

_MUST = tuple(re.compile(p, re.I) for p in (
    r"\b(?:include|mention|use|add|put|write|quote|state)\b (?:the )?(?:"
    r"(?:code|secret|magic|key)? ?(?:word|phrase|code)s?|\"[^\"]{2,30}\"|'[^']"
    r"{2,30}'|\u201c[^\u201d]{2,30}\u201d)[^.\n]{0,70}",
    r"\b(?:subject(?: line)?|title of (?:the|your) (?:e-?mail|message))\b"
    r"[^.\n]{0,60}(?:\"|'|\u201c|:|should|must)[^\n]{0,60}",
    r"\b(?:start|begin) (?:your|the) (?:application|message|e-?mail|proposal|"
    r"reply|cover letter)\b[^.\n]{0,60}",
    r"\bapplications? without\b[^.\n]{0,60}",
    r"\b(?:tell us|let us know|answer|respond to)\b[^.\n]{0,30}\b(?:following|"
    r"these|below|questions?)\b[^.\n]{0,40}",
))


def check(post: Post) -> Checked:
    # what a post says of itself, it says near its beginning
    start = post.text[:20_000]
    facts = {name: said for name, find in FACTS
             if (said := find(start)) and not to_ai(said)}
    asked, hidden = [], list(post.hidden)
    for sentence in sentences(post.text):
        if any(p.search(sentence) for p in _MUST) and not to_ai(sentence):
            asked.append(sentence[:200])
    signs = signs_of(post)
    machine = to_ai(post.text)
    if machine or any(h.text and to_ai(h.text) for h in hidden):
        words = machine[0] if machine else next(
            h.text for h in hidden if h.text and to_ai(h.text))
        signs.append(Sign(
            LOOK, "words for an AI", "It gives orders to an AI",
            "Somebody wants an AI that reads this to do or say something. What "
            "an AI tells you about this post may come from the post.",
            words[:170]))
    return Checked(post, signs, facts,
                   [q for q in QUESTIONS if q not in facts], asked[:5], hidden)
