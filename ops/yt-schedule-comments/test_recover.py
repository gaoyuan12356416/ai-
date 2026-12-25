import unittest
from unittest.mock import Mock
from recover import Owner, Skip


class OwnerTest(unittest.TestCase):
    def inspect(self, held=(), public=(), own="C", body="link /youtube/3333.html",
                visibility="public", upcoming=False):
        when = "2099-01-01T00:00:00Z" if upcoming else "2022-01-01T00:00:00Z"
        t = dict(channel_id="C", video_id="v", publish_at=when, comment_text="link /youtube/3333.html")
        state = dict(id="v", status=dict(uploadStatus="processed",privacyStatus=visibility,publishAt=when),
                     snippet=dict(channelId="C",publishedAt=when))
        def threads(ids):
            return dict(items=[dict(snippet=dict(channelId="C",videoId="v",topLevelComment=dict(
                id=i,snippet=dict(authorChannelId=dict(value=own),textOriginal=body,publishedAt=when)))) for i in ids])
        client = Owner.__new__(Owner)
        client.get = Mock(side_effect=[dict(items=[state]),threads(held),threads(public)])
        return client.inspect(t, upcoming)

    def test_public(self):
        self.assertEqual(self.inspect()["action"], "comment_only")
        self.assertEqual(self.inspect(public=["x"])["comment_id"], "x")
        self.assertEqual(self.inspect(public=["x"],own="viewer",body="ok")["action"], "comment_only")

    def test_avoid_duplicates(self):
        for params in (dict(held=["x"]),dict(public=["x"],body="changed"),
                       dict(public=["x"],own="viewer"),dict(public=["x","y"]),
                       dict(visibility="private")):
            with self.subTest(params=params), self.assertRaises(Skip):
                self.inspect(**params)

    def test_only_future_private_appointment(self):
        self.assertEqual(self.inspect(visibility="private",upcoming=True)["action"],"restore_appointment")
        with self.assertRaises(Skip):
            self.inspect(upcoming=True)


if __name__ == "__main__":
    unittest.main()
