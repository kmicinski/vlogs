cat > $KV_UI/vlogs/t3/project.yaml <<YAML
title: t3
date: '2026-12-02'
style: {fade_in: 0, fade_out: 0}
timeline:
- clip: clips/main.webm
  in: 0
  out: 30
  id: s1
- clip: clips/broll.webm
  in: 5
  out: 15
  id: s2
- clip: clips/c3.webm
  in: 0
  out: 8
  id: s3
- clip: clips/main.webm
  in: 30
  out: 50
  id: s4
YAML
rm -f $KV_UI/vlogs/t3/cache/history.json
