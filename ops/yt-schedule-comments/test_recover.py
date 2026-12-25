import unittest
from unittest.mock import Mock
from recover import Owner, Skip
from verify import public_comment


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

    def test_public_receipt_requires_independent_exact_match(self):
        task = dict(video_id="v",channel_id="C",comment_id="one",comment_text="text")
        def item(cid):
            return dict(snippet=dict(videoId="v",channelId="C",topLevelComment=dict(id=cid,
                snippet=dict(textDisplay="text",publishedAt="time",authorChannelId=dict(value="C")))))
        viewer = dict(channel_id="viewer")
        client = Mock()
        client.get.side_effect = [dict(items=[],nextPageToken="two"),dict(items=[item("one")])]
        self.assertEqual(public_comment(client, viewer, task), "time")
        with self.assertRaises(Skip):
            public_comment(client, task, task)
        for items in ([], [item("two")], [item("one"), item("two")]):
            client.get.side_effect = [dict(items=items)]
            with self.assertRaises(Skip):
                public_comment(client, viewer, task)


if __name__ == "__main__":
    unittest.main()
