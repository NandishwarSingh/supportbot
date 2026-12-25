"""Finds the names in the data that a customer probably meant, through typos and Hinglish spellings."""
import re
from difflib import SequenceMatcher

COMMON = set("""a an the and or for from with without this that these those there they them then than will would could should have has had do does did
is are was were be been can may what which who when where how why much many any some all only just also more most less least best your you our we i my me
it its of on in at to by not no yes hi hello hey please thanks thank sir madam want need tell know give show find get take buy book
cost price rate cheap cheapest cheaper available availability stock today tomorrow yesterday now open close time day days week month year long left offer discount total
hai hain ka ki ke ko kya kaun kaunsa kaunsi kitna kitne kitni mein main se par aur ya nahi nahin mujhe mera meri mere aap apka aapke apke hum koi kuch bhi
chahiye milega milta hoga hota batao bataiye dikhao kab kahan kaise wala wale wali sabse sasta mehnga liye baad pehle abhi aaj kal haan ji bhai kar karo sakte sakta""".split())
SPELLINGS = (("ph", "f"), ("ck", "k"), ("sh", "s"), ("th", "t"), ("dh", "d"), ("bh", "b"), ("gh", "g"), ("kh", "k"), ("ee", "i"), ("oo", "u"),
             ("z", "s"), ("w", "v"), ("q", "k"), ("c", "k"), ("x", "ks"), ("y", "i"))


def sound(word):
    """Spellings that sound alike get the same key: matress and mattress, seekh and sikh."""
    word = re.sub(r"(.)\1+", r"\1", word)
    for a, b in SPELLINGS:
        word = word.replace(a, b)
    return word[:1] + re.sub(r"[aeiou]", "", word[1:])


def alike(said, word):
    """How close two words are, from 0 to 1."""
    if said == word:
        return 1.0
    if min(len(said), len(word)) < 4:
        return 0.0
    if said.startswith(word) or word.startswith(said):
        return 0.92
    same_sound = said[0] == word[0] and sound(said) == sound(word) and len(sound(said)) > 2
    return max(SequenceMatcher(None, said, word).ratio(), 0.88 if same_sound else 0)


def words(text):
    return re.findall(r"[^\W\d_]{2,}|\d+", text.lower())


class Names:
    def __init__(self):
        self.places = {}   # value -> the columns it is found in
        self.words = {}    # word -> the values it is part of

    def add(self, value, place):
        if value not in self.places:
            for w in set(words(value)):
                self.words.setdefault(w, set()).add(value)
        self.places.setdefault(value, []).append(place)

    def like(self, messages, most=10):
        """The values that share a telling word with what the customer said, best first."""
        said = sorted({w for m in messages for w in words(m)} - COMMON)
        close = {}  # value -> {its word: how well it was matched}
        for s in said:
            for w, values in self.words.items():
                if (score := alike(s, w)) >= 0.8:
                    for v in values:
                        close.setdefault(v, {})[w] = max(score, close.get(v, {}).get(w, 0))
        ranked = []
        for value, hits in close.items():
            telling = [score for w, score in hits.items() if len(w) > 2 and not w.isdigit()]
            if telling:
                ranked.append((-sum(telling) - len(hits) / len(set(words(value))), value))
        return [(value, self.places[value]) for _, value in sorted(ranked)[:most]]
