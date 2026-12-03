rm -rf $KV_UI/vlogs/t7/cache $KV_UI/vlogs/t7/clips/CAM_0001.mp4
cat > $KV_UI/vlogs/t7/project.yaml <<YAML
title: t7
date: '2026-12-02'
style: {fade_in: 0, fade_out: 0}
timeline:
- clip: clips/REC_a.webm
  in: 10
  out: 40
  mic: DJI MIC MINI
  cam: Anker PowerConf C200
  markers: [12.5]
  id: s1
- clip: clips/REC_c.webm
  in: 0
  out: 20
  id: s2
- clip: clips/REC_a.webm
  in: 60
  out: 100
  id: s3
videos:
- clip: clips/REC_b.webm
  at: 35
  in: 20
  out: 30
  take: audio/VO_x.m4a
  cam: Anker PowerConf C200
  id: b1
YAML
