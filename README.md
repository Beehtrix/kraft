# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/itsOmidKarami/kraft/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                             |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------- | -------: | -------: | ------: | --------: |
| src/kraft/\_\_init\_\_.py                        |        0 |        0 |    100% |           |
| src/kraft/\_\_main\_\_.py                        |        4 |        4 |      0% |       1-6 |
| src/kraft/acp/\_\_init\_\_.py                    |        0 |        0 |    100% |           |
| src/kraft/acp/client.py                          |      566 |       73 |     87% |59, 114-115, 130-131, 160, 162, 177-179, 182, 190, 198, 328, 345, 352-356, 492-493, 517-518, 532, 538, 574-575, 598, 601, 635-637, 644-651, 713-717, 725-726, 735, 750-759, 787, 789, 792-793, 804-805, 816-822, 825, 832, 843-846, 850-851 |
| src/kraft/acp/conformance.py                     |      193 |       31 |     84% |69, 173, 288-311, 324-334 |
| src/kraft/acp/entry.py                           |       47 |        0 |    100% |           |
| src/kraft/acp/launch.py                          |       62 |        0 |    100% |           |
| src/kraft/acp/log.py                             |       59 |        0 |    100% |           |
| src/kraft/acp/probe.py                           |       82 |       10 |     88% |53, 55, 58-62, 64, 73, 113, 116-117 |
| src/kraft/acp/spec.py                            |       34 |        0 |    100% |           |
| src/kraft/acp/tools.py                           |       18 |        0 |    100% |           |
| src/kraft/acp/wire.py                            |       39 |        1 |     97% |        64 |
| src/kraft/adapters/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/kraft/adapters/agent.py                      |      475 |       22 |     95% |462, 565-566, 859, 937-940, 1016-1019, 1135-1136, 1229, 1449-1450, 1482-1488 |
| src/kraft/adapters/artifact\_notes.py            |        2 |        0 |    100% |           |
| src/kraft/adapters/beads.py                      |       64 |       20 |     69% |61, 94-100, 134, 137-138, 194-202 |
| src/kraft/adapters/forge/\_\_init\_\_.py         |       10 |        0 |    100% |           |
| src/kraft/adapters/forge/api\_account.py         |       82 |        2 |     98% |    46, 49 |
| src/kraft/adapters/forge/ci.py                   |       53 |        0 |    100% |           |
| src/kraft/adapters/forge/credentials.py          |      316 |       19 |     94% |98-99, 144-145, 157-158, 175-176, 178, 237, 259, 284, 293, 412, 437-439, 458-459 |
| src/kraft/adapters/forge/gh.py                   |      605 |       28 |     95% |780, 826, 839, 924, 939-940, 949, 981-982, 1050-1052, 1161, 1184, 1203, 1235-1236, 1249-1250, 1301, 1374-1375, 1408, 1457, 1477-1478, 1497-1498 |
| src/kraft/adapters/forge/git.py                  |      293 |       15 |     95% |275-276, 293-294, 317-318, 350-352, 416-418, 613-620, 1019 |
| src/kraft/adapters/forge/git\_auth.py            |      183 |        1 |     99% |       276 |
| src/kraft/adapters/forge/github\_api.py          |       27 |        0 |    100% |           |
| src/kraft/adapters/forge/github\_queries.py      |      108 |        6 |     94% |100, 115, 127, 144-145, 151 |
| src/kraft/adapters/forge/gitlab\_api.py          |       11 |        0 |    100% |           |
| src/kraft/adapters/forge/glab.py                 |      663 |       28 |     96% |397, 409, 411, 586, 685-686, 769, 807-808, 906, 919, 964-965, 1057, 1143, 1234-1235, 1280, 1290-1291, 1293, 1346, 1363, 1430-1431, 1561, 1604-1605 |
| src/kraft/adapters/forge/http.py                 |      190 |        3 |     98% |80-81, 358 |
| src/kraft/adapters/forge/models.py               |      525 |        3 |     99% |1130, 1145, 1257 |
| src/kraft/adapters/forge/mr.py                   |      178 |       12 |     93% |95, 161-169, 359-362, 434, 442 |
| src/kraft/adapters/forge/open\_threads.py        |       67 |        4 |     94% |101-103, 120 |
| src/kraft/adapters/forge/probe.py                |      189 |        7 |     96% |71, 73, 112, 193, 206, 305-306 |
| src/kraft/adapters/forge/replies/\_\_init\_\_.py |        0 |        0 |    100% |           |
| src/kraft/adapters/forge/replies/body.py         |      264 |        6 |     98% |90, 96, 111, 120, 168, 372 |
| src/kraft/adapters/forge/replies/facts.py        |       53 |        0 |    100% |           |
| src/kraft/adapters/forge/replies/gate.py         |       99 |        4 |     96% |107, 140, 152, 200 |
| src/kraft/adapters/forge/replies/owed.py         |       34 |        0 |    100% |           |
| src/kraft/adapters/forge/replies/record.py       |       80 |        1 |     99% |       123 |
| src/kraft/adapters/forge/replies/send.py         |      152 |        7 |     95% |228-229, 246, 250-252, 255 |
| src/kraft/adapters/forge/run.py                  |     1208 |       39 |     97% |207-208, 411, 426-427, 725, 793, 877-879, 897, 1040-1044, 1108, 1401, 1846, 2094-2095, 2156-2158, 2188, 2312-2313, 2325, 2566-2567, 2615-2626, 3492, 3611-3617, 3646 |
| src/kraft/adapters/forge/settle.py               |       95 |        0 |    100% |           |
| src/kraft/adapters/forge/transport.py            |      141 |        5 |     96% |142-143, 181, 223, 274 |
| src/kraft/adapters/hook\_install.py              |      250 |       12 |     95% |91, 186-189, 265-266, 291-292, 345-346, 416 |
| src/kraft/adapters/profiles.py                   |       42 |        0 |    100% |           |
| src/kraft/adapters/subprocess.py                 |      684 |       20 |     97% |239, 413-414, 698, 773, 814-815, 907-908, 1095-1096, 1102-1103, 1586, 1588, 1599, 1723-1724, 1768-1769 |
| src/kraft/addons/\_\_init\_\_.py                 |        0 |        0 |    100% |           |
| src/kraft/addons/builtin.py                      |      195 |        2 |     99% |   40, 197 |
| src/kraft/addons/config.py                       |      153 |        3 |     98% |152, 154, 166 |
| src/kraft/addons/drift.py                        |       89 |        6 |     93% |93-94, 109-110, 141-142 |
| src/kraft/addons/fetch.py                        |      326 |       16 |     95% |100-101, 196, 222-223, 265, 269, 409, 433, 525-526, 531-536 |
| src/kraft/addons/flow.py                         |      105 |        5 |     95% |96, 98, 100, 136-137 |
| src/kraft/addons/harnesses.py                    |       62 |        4 |     94% |39-40, 42, 113 |
| src/kraft/addons/inherit.py                      |      350 |        7 |     98% |69-70, 346, 433, 513, 520, 635 |
| src/kraft/addons/load.py                         |      513 |       36 |     93% |109, 204, 272-273, 462-463, 519-520, 603-604, 796-797, 826-827, 849-850, 871, 879-880, 940-941, 965, 970, 992-993, 995, 998-999, 1001, 1008-1009, 1025, 1052-1053, 1082-1083 |
| src/kraft/addons/manifest.py                     |      213 |        9 |     96% |122, 142, 148-150, 221, 258, 319-320 |
| src/kraft/addons/repo\_library.py                |      380 |       22 |     94% |88-89, 109, 115, 131-132, 225-226, 299-300, 314, 327, 345, 409-410, 429-430, 609-610, 660-661, 665 |
| src/kraft/addons/review.py                       |      315 |        9 |     97% |148-149, 198-199, 269, 387-390 |
| src/kraft/addons/update.py                       |      939 |       31 |     97% |110, 314-315, 333-334, 362-363, 386-387, 600, 639-640, 689-690, 837, 900-901, 1067-1068, 1136, 1142, 1330-1332, 1411-1412, 1622, 1639, 1648, 1738, 1876 |
| src/kraft/analytics.py                           |      283 |        7 |     98% |69-70, 191, 197, 504-506 |
| src/kraft/answers.py                             |      131 |        3 |     98% |206, 209, 290 |
| src/kraft/api/\_\_init\_\_.py                    |       53 |        0 |    100% |           |
| src/kraft/api/apidocs.py                         |       24 |        0 |    100% |           |
| src/kraft/api/config\_check.py                   |      505 |       46 |     91% |135, 212, 227-228, 302, 338-339, 349-350, 376, 379-380, 455-456, 458, 475-476, 503, 542, 617-620, 645, 785-786, 803-804, 806, 808-813, 831-832, 847-848, 959-960, 979, 1001-1004, 1007-1008 |
| src/kraft/api/deps.py                            |      674 |       32 |     95% |106-107, 208-209, 215, 286-287, 761, 953, 956-958, 1090, 1106, 1108, 1153-1154, 1182-1183, 1225-1226, 1235-1236, 1245-1246, 1385-1386, 1421, 1424, 1427, 1455-1456 |
| src/kraft/api/item\_ids.py                       |       26 |        0 |    100% |           |
| src/kraft/api/perimeter.py                       |      133 |        2 |     98% |  271, 426 |
| src/kraft/api/routes/\_\_init\_\_.py             |        0 |        0 |    100% |           |
| src/kraft/api/routes/admin.py                    |       88 |        1 |     99% |       138 |
| src/kraft/api/routes/artifacts.py                |      309 |       13 |     96% |165, 223-224, 345-352, 399-400, 461, 490, 662 |
| src/kraft/api/routes/auth.py                     |       74 |        0 |    100% |           |
| src/kraft/api/routes/board.py                    |      569 |        4 |     99% |745, 1150, 1249, 1252 |
| src/kraft/api/routes/check.py                    |       20 |        0 |    100% |           |
| src/kraft/api/routes/drafts.py                   |      321 |       10 |     97% |273, 289, 306, 366-367, 373, 389, 406, 460, 576 |
| src/kraft/api/routes/forge\_reads.py             |       74 |        0 |    100% |           |
| src/kraft/api/routes/forges.py                   |      252 |        5 |     98% |98-99, 194, 308, 313 |
| src/kraft/api/routes/gates.py                    |      209 |       10 |     95% |135, 138, 157, 288, 452-453, 545-546, 573-574 |
| src/kraft/api/routes/harnesses.py                |      101 |        1 |     99% |       281 |
| src/kraft/api/routes/kraft\_default.py           |        7 |        0 |    100% |           |
| src/kraft/api/routes/lifecycle.py                |     1455 |       70 |     95% |285, 288-289, 294-295, 385, 402, 504, 517, 601-604, 625-626, 647, 806, 855-856, 907, 1185, 1252, 1299-1310, 1346-1347, 1442, 1462, 1585-1586, 1596, 1780-1781, 1832, 1919, 1921, 1966, 2128, 2161, 2170, 2250, 2373-2374, 2447, 2635, 2640-2641, 2657, 2759, 2857-2858, 2868, 2964-2965, 3015-3016, 3018, 3131, 3270-3271, 3328, 3394, 3404, 3418-3419, 3486, 3497-3499, 3509 |
| src/kraft/api/routes/one\_off.py                 |       48 |        0 |    100% |           |
| src/kraft/api/routes/one\_off\_editor.py         |       86 |        1 |     99% |       119 |
| src/kraft/api/routes/repos.py                    |      427 |       21 |     95% |114-115, 142-143, 283, 353-354, 365, 431-432, 462, 479-480, 558-559, 734-735, 894-895, 920-921 |
| src/kraft/api/routes/review.py                   |      364 |       14 |     96% |86, 90, 101, 164, 205, 237, 277, 279, 290, 354, 540, 585-586, 683 |
| src/kraft/api/routes/search.py                   |      158 |       11 |     93% |50-51, 85-88, 91, 138, 151-152, 191-192, 253 |
| src/kraft/api/routes/sessions.py                 |      216 |       10 |     95% |172, 223, 228, 395, 470-472, 476, 478, 481 |
| src/kraft/api/routes/settings.py                 |      502 |       29 |     94% |102-103, 147-148, 260-261, 270-271, 290-291, 375, 403-404, 570-573, 576, 620-621, 684-687, 690-691, 728-729, 791-792, 807-808, 842 |
| src/kraft/api/routes/storage.py                  |       51 |        0 |    100% |           |
| src/kraft/api/routes/work\_items.py              |      606 |       38 |     94% |202, 351-352, 619-622, 745-763, 856, 858-859, 1003, 1025-1026, 1265, 1281, 1300, 1319-1320, 1462-1463, 1540-1541, 1546 |
| src/kraft/api/routes/workers.py                  |      244 |       14 |     94% |79-80, 105-106, 143, 155, 182-183, 199-203, 236, 305 |
| src/kraft/api/schemas.py                         |       67 |        0 |    100% |           |
| src/kraft/api/startup.py                         |      325 |       14 |     96% |331-332, 409-410, 415-416, 439-440, 448-449, 477-480, 497-498 |
| src/kraft/apply.py                               |      176 |        8 |     95% |73, 100-101, 168-169, 248-249, 287 |
| src/kraft/archive.py                             |       61 |        7 |     89% |61-63, 112-115 |
| src/kraft/auth.py                                |       75 |        8 |     89% |44, 48, 50-51, 96-99 |
| src/kraft/auto\_escalate\_delay.py               |       54 |        5 |     91% |72, 192-195 |
| src/kraft/automated\_review.py                   |       52 |        3 |     94% |37, 83, 122 |
| src/kraft/builtins.py                            |      892 |       48 |     95% |157, 249, 331, 454, 468, 533, 550, 558, 629-630, 650-651, 906, 1029-1030, 1165, 1184, 1242-1243, 1353-1354, 1568, 1687, 1722-1724, 1742-1743, 1831, 1837-1840, 1896-1897, 1909-1910, 1942-1943, 1986-1987, 2000, 2020-2021, 2036-2037, 2615-2618 |
| src/kraft/cap\_levels.py                         |       59 |        0 |    100% |           |
| src/kraft/capabilities.py                        |       40 |        3 |     92% | 79-80, 83 |
| src/kraft/caps.py                                |      359 |       17 |     95% |143, 382, 416, 427, 455, 584, 663, 703-705, 756, 759, 817, 830-833 |
| src/kraft/carried.py                             |      154 |        6 |     96% |110, 113, 164-167 |
| src/kraft/ci\_reruns.py                          |       34 |        0 |    100% |           |
| src/kraft/cli/\_\_init\_\_.py                    |       62 |       12 |     81% |110-116, 149-156, 163 |
| src/kraft/cli/addon.py                           |      646 |       34 |     95% |173-174, 189, 211, 226-227, 230, 263, 270, 272-273, 307, 320-328, 585, 590, 618, 703, 740-741, 743, 747, 771, 803, 806-807, 937-938, 963-964, 1009, 1019-1020, 1025 |
| src/kraft/cli/admin.py                           |     1161 |      106 |     91% |100, 220, 232-233, 243-247, 263, 318, 354-355, 450-451, 459, 473, 588, 721, 748, 878-879, 971-972, 1024-1026, 1045-1046, 1143-1146, 1294-1295, 1407, 1480-1481, 1501, 1514-1515, 1517, 1527-1528, 1533, 1536, 1541-1544, 1548-1551, 1562-1563, 1578-1579, 1596-1597, 1606-1607, 1613-1617, 1644-1646, 1658, 1669-1674, 1686-1692, 1731-1732, 1765-1766, 1853-1855, 1859-1879, 2008, 2031-2033, 2091, 2105-2109, 2152, 2158 |
| src/kraft/cli/common.py                          |       27 |        0 |    100% |           |
| src/kraft/cli/forge.py                           |      220 |       15 |     93% |69, 82, 109, 111, 118, 131-132, 158, 198, 222, 272, 274-276, 290 |
| src/kraft/cli/item.py                            |      477 |       13 |     97% |38, 285-286, 410, 423, 521-528, 532, 614-615, 628, 687 |
| src/kraft/cli/repo.py                            |      577 |       28 |     95% |143, 151, 176, 189-190, 215, 247, 249, 349, 384, 445, 512, 546, 557, 594, 655, 676, 690, 730-731, 746, 754, 812-818, 886-887 |
| src/kraft/cli/templates.py                       |      112 |        1 |     99% |       157 |
| src/kraft/cli/verify.py                          |      195 |        8 |     96% |134, 268-271, 298, 314, 321 |
| src/kraft/cli/view.py                            |      378 |       10 |     97% |120, 186, 372, 394, 404, 514-515, 551-557 |
| src/kraft/cli/worker.py                          |      211 |       41 |     81% |89, 193, 196-219, 223-233, 237-248, 252-254, 259 |
| src/kraft/client/\_\_init\_\_.py                 |        5 |        0 |    100% |           |
| src/kraft/client/actions.py                      |      297 |       37 |     88% |77, 132, 170, 209, 227, 266, 279, 352, 390, 458, 483, 485, 487, 494-495, 524, 533-537, 616-617, 665, 708, 749, 766, 794, 859, 882, 887-890, 895, 901, 1012 |
| src/kraft/client/context.py                      |       72 |        3 |     96% | 65-66, 84 |
| src/kraft/client/reads.py                        |      255 |       13 |     95% |370, 374, 510, 565, 730-731, 736, 741, 748, 759-760, 767, 772 |
| src/kraft/client/remote.py                       |      110 |        7 |     94% |126-128, 175-181 |
| src/kraft/client/transport.py                    |      160 |        5 |     97% |220, 335-336, 349-350 |
| src/kraft/config.py                              |      844 |       21 |     98% |112, 135, 192-194, 210-212, 263-264, 322-323, 486, 841, 1089, 1133-1134, 1176, 1352-1353, 1440 |
| src/kraft/config\_schemas.py                     |      155 |        7 |     95% |   344-350 |
| src/kraft/console/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| src/kraft/console/acts.py                        |       92 |        1 |     99% |        38 |
| src/kraft/console/app.py                         |      483 |        4 |     99% |348-349, 410, 690 |
| src/kraft/console/chain.py                       |      201 |        3 |     99% |213, 226-227 |
| src/kraft/console/dialogs.py                     |      212 |        2 |     99% |  230, 369 |
| src/kraft/console/live.py                        |      105 |        1 |     99% |       114 |
| src/kraft/console/moments.py                     |       78 |        0 |    100% |           |
| src/kraft/console/output.py                      |       53 |        0 |    100% |           |
| src/kraft/console/panels.py                      |       97 |        4 |     96% |59, 157-159 |
| src/kraft/console/prompt.py                      |      140 |        4 |     97% |56, 130, 149, 192 |
| src/kraft/console/pulse.py                       |      128 |        0 |    100% |           |
| src/kraft/console/runner.py                      |      113 |        0 |    100% |           |
| src/kraft/console/screens/\_\_init\_\_.py        |       19 |        1 |     95% |        28 |
| src/kraft/console/screens/addons.py              |      245 |        5 |     98% |309-312, 317, 406 |
| src/kraft/console/screens/board.py               |      405 |        9 |     98% |397, 400, 411, 540, 576-580 |
| src/kraft/console/screens/item.py                |      495 |       10 |     98% |470, 482-483, 506, 555, 647-648, 674, 733-734 |
| src/kraft/console/screens/item\_chain.py         |      138 |        4 |     97% |68-69, 172, 192 |
| src/kraft/console/screens/item\_menu.py          |      116 |        5 |     96% |136, 144-147 |
| src/kraft/console/screens/new\_item.py           |      103 |        4 |     96% |143-145, 178 |
| src/kraft/console/screens/repos.py               |       86 |        2 |     98% |   105-106 |
| src/kraft/console/screens/server.py              |      235 |        9 |     96% |303, 335, 362-364, 373, 376-378 |
| src/kraft/console/signin.py                      |       21 |        2 |     90% |    17, 21 |
| src/kraft/console/status.py                      |       91 |        0 |    100% |           |
| src/kraft/console/tail.py                        |       49 |        1 |     98% |        68 |
| src/kraft/console/theme.py                       |        3 |        0 |    100% |           |
| src/kraft/console/words.py                       |      461 |        5 |     99% |113, 426, 464, 596, 624 |
| src/kraft/db.py                                  |      151 |        4 |     97% |1574, 1600-1602 |
| src/kraft/detect.py                              |     1085 |       63 |     94% |202, 357-359, 366-368, 455-462, 483, 578-579, 593, 601, 615, 635, 680, 686, 900, 913, 931, 949, 951, 1012-1013, 1087-1088, 1102, 1178, 1181, 1260, 1272, 1285, 1314-1316, 1326, 1467-1468, 1579, 1669-1670, 1672, 1845-1863, 1950 |
| src/kraft/doctor.py                              |      917 |       40 |     96% |107-108, 202, 366-367, 447-448, 512, 516, 589, 593, 639-640, 658-659, 747-748, 794-801, 883, 1255, 1267-1268, 1424-1425, 1496-1497, 1591, 1636, 1646, 1702-1703, 1718, 1814-1815, 1843, 1847-1848, 1874-1875 |
| src/kraft/drafts/\_\_init\_\_.py                 |        0 |        0 |    100% |           |
| src/kraft/drafts/areas.py                        |        6 |        0 |    100% |           |
| src/kraft/drafts/authored.py                     |      258 |       14 |     95% |102, 154, 178, 336, 349, 354, 362, 375-376, 396, 401, 407, 425, 430 |
| src/kraft/drafts/config.py                       |      114 |        9 |     92% |47, 102-103, 121-122, 173-174, 176-177 |
| src/kraft/drafts/extending.py                    |      402 |       15 |     96% |137, 160, 240, 252, 285, 290, 316, 361, 377, 386, 418, 422, 437, 481, 623 |
| src/kraft/drafts/harnesses.py                    |      335 |       19 |     94% |150, 168, 179, 255, 258, 260, 271, 273, 281, 285-288, 291, 295, 363, 374, 458-460 |
| src/kraft/drafts/intake.py                       |      117 |        4 |     97% |47, 110-111, 181 |
| src/kraft/drafts/item.py                         |       89 |        2 |     98% |   88, 118 |
| src/kraft/drafts/ops.py                          |      852 |       72 |     92% |96, 189-190, 211, 220, 222, 227, 233, 239, 245-246, 252-253, 269, 274, 368, 375-376, 432, 469, 471, 473, 513, 552-553, 583, 614, 634, 656, 661-662, 667, 677, 714, 761, 777-782, 794, 819, 852, 860, 866, 888, 914, 943, 947, 950, 977, 1029, 1054, 1072, 1098, 1115, 1117, 1121-1123, 1126, 1129, 1144, 1147, 1174, 1180-1181, 1191, 1193, 1306-1307 |
| src/kraft/drafts/policy.py                       |      178 |       12 |     93% |65, 79, 96-98, 113, 181, 194-195, 255, 257, 260 |
| src/kraft/drafts/policy\_caps.py                 |       60 |        3 |     95% | 43, 49-50 |
| src/kraft/drafts/preserve.py                     |      337 |       19 |     94% |117, 137, 140, 230-231, 266-267, 270, 420-427, 432, 449, 553, 601 |
| src/kraft/drafts/repos.py                        |      164 |        8 |     95% |38, 46, 51, 79, 184, 227, 232-233 |
| src/kraft/drafts/resolve.py                      |      542 |       26 |     95% |125, 132-133, 189-190, 219, 225-226, 297-298, 393-394, 409-410, 449, 467, 655, 672, 680, 835, 843-844, 859, 891, 923-924 |
| src/kraft/drafts/store.py                        |       78 |        0 |    100% |           |
| src/kraft/escalate.py                            |      236 |        5 |     98% |217, 323, 471, 656-667 |
| src/kraft/events.py                              |       34 |        0 |    100% |           |
| src/kraft/executor/\_\_init\_\_.py               |       10 |        0 |    100% |           |
| src/kraft/executor/context.py                    |       77 |        2 |     97% |  323, 357 |
| src/kraft/executor/dispatch.py                   |     1325 |       37 |     97% |153-154, 354, 413, 442, 460, 471, 506, 543, 605, 641-642, 792, 1540-1542, 1596-1597, 1861-1863, 2187-2188, 2200-2202, 2274, 2308-2311, 2794, 2804, 3667, 3727, 4140, 4146 |
| src/kraft/executor/entry.py                      |      204 |        1 |     99% |       490 |
| src/kraft/executor/fallback.py                   |       87 |        0 |    100% |           |
| src/kraft/executor/gates.py                      |      480 |       11 |     98% |281, 498, 501, 504, 509, 1043, 1057, 1074, 1188-1189, 1599 |
| src/kraft/executor/join.py                       |      368 |       32 |     91% |97, 104, 142-143, 152, 162, 197, 209, 316, 318, 321-324, 430-432, 435-437, 452-459, 490, 496, 526-528, 623-626, 708-709 |
| src/kraft/executor/prompts.py                    |      212 |        7 |     97% |245-252, 371, 685 |
| src/kraft/executor/read\_only.py                 |       82 |        2 |     98% |   84, 105 |
| src/kraft/executor/replies.py                    |      710 |       42 |     94% |158, 179, 280, 285-287, 400-401, 409-410, 611, 659-660, 663-664, 674, 684, 835, 853, 857, 915-916, 933-935, 937, 974, 999-1001, 1051, 1057-1059, 1104-1105, 1114, 1212, 1271, 1273, 1321, 1328, 1333 |
| src/kraft/executor/reply\_round.py               |       72 |        1 |     99% |       151 |
| src/kraft/executor/resuming.py                   |       96 |        2 |     98% |  165, 208 |
| src/kraft/executor/retry.py                      |       26 |        0 |    100% |           |
| src/kraft/executor/round\_prompts.py             |      191 |        5 |     97% |369, 406, 427-428, 467 |
| src/kraft/executor/slices.py                     |      223 |       19 |     91% |82, 96, 126, 131, 188, 295-296, 360-362, 372-374, 432-433, 453, 477-479, 488 |
| src/kraft/executor/stops.py                      |      177 |        0 |    100% |           |
| src/kraft/executor/walk.py                       |     1364 |       43 |     97% |113-114, 914, 1015, 1055-1056, 1189, 1283, 1289, 1364-1367, 1374-1375, 1409, 1414-1415, 1521, 1534, 1580, 1763-1764, 1807-1808, 1811, 1926-1931, 2375, 2421, 2445, 2562, 2627, 2877-2878, 3032, 3283, 3620, 3776, 3867, 4257 |
| src/kraft/findings.py                            |      135 |        0 |    100% |           |
| src/kraft/forges.py                              |      224 |        6 |     97% |30-31, 56-57, 221-222 |
| src/kraft/gate\_review.py                        |      185 |        6 |     97% |179-180, 214-217, 322, 560 |
| src/kraft/grants.py                              |       64 |        0 |    100% |           |
| src/kraft/harness.py                             |      475 |       20 |     96% |254, 279, 300, 320, 327, 334, 346, 503, 737, 739, 741, 750, 775-776, 813, 817, 902-904, 1019 |
| src/kraft/ids.py                                 |       29 |        0 |    100% |           |
| src/kraft/index/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| src/kraft/index/chunk.py                         |       44 |        1 |     98% |        65 |
| src/kraft/index/db.py                            |       68 |        5 |     93% |158-159, 168-170 |
| src/kraft/index/embed.py                         |       75 |        9 |     88% |42-43, 80, 100-102, 122-124 |
| src/kraft/index/ingest.py                        |      282 |        9 |     97% |242-243, 397, 487-489, 599-601 |
| src/kraft/index/service.py                       |      470 |       31 |     93% |141-143, 159, 164, 219, 291-293, 330, 349-351, 404-405, 410, 413-414, 642, 693-694, 710, 728, 732-733, 928, 931, 937, 960, 963, 1021 |
| src/kraft/init.py                                |       53 |        2 |     96% |     62-64 |
| src/kraft/inplace/\_\_init\_\_.py                |       44 |        0 |    100% |           |
| src/kraft/inplace/base.py                        |      127 |        5 |     96% |96-98, 252, 267 |
| src/kraft/inplace/copy.py                        |       74 |        0 |    100% |           |
| src/kraft/inplace/rebasing.py                    |      122 |        9 |     93% |71, 103, 110-111, 118, 138-139, 239-240 |
| src/kraft/inplace/taking.py                      |      146 |        4 |     97% |43, 50, 64, 221 |
| src/kraft/inplace/task\_check.py                 |      207 |        3 |     99% |188, 354-355 |
| src/kraft/intake.py                              |      144 |       13 |     91% |58, 102-104, 120, 163-164, 202-204, 245-250, 287 |
| src/kraft/intent.py                              |      198 |        9 |     95% |91-92, 186, 203, 264-265, 321-322, 339 |
| src/kraft/item\_paths.py                         |      355 |       67 |     81% |160, 273-274, 283-286, 288-289, 479, 507, 536-537, 551-554, 566-582, 592-596, 599-601, 618-633, 640-641, 655, 669-672, 756-757, 779 |
| src/kraft/logs.py                                |      292 |        9 |     97% |107, 112, 279, 296, 312-313, 321-322, 448 |
| src/kraft/mcp.py                                 |      194 |        2 |     99% |   817-818 |
| src/kraft/mr\_poller.py                          |       68 |        9 |     87% |78-79, 91-92, 98, 133-136 |
| src/kraft/node\_runs.py                          |      104 |        5 |     95% |51, 116-117, 154-155 |
| src/kraft/notify.py                              |      201 |       17 |     92% |185-186, 215-217, 296-303, 316-319, 368-371, 400 |
| src/kraft/outputs.py                             |      265 |       25 |     91% |125, 145-146, 149, 153-154, 158-164, 216-217, 225-226, 297-300, 344, 366, 368, 416-417 |
| src/kraft/overrides.py                           |      127 |        6 |     95% |140, 144, 224-225, 231-232 |
| src/kraft/paths.py                               |      108 |        0 |    100% |           |
| src/kraft/permission\_hooks.py                   |       70 |        1 |     99% |        40 |
| src/kraft/permission\_rules.py                   |       40 |        0 |    100% |           |
| src/kraft/pidfile.py                             |      126 |       19 |     85% |51-52, 57-58, 80-81, 119, 136, 147-148, 162-163, 171-172, 174, 198-199, 201-202 |
| src/kraft/policy.py                              |      873 |       25 |     97% |193, 225, 350-351, 680, 685-686, 1415, 1619, 1873-1882, 1962, 1969, 1983, 1987-1991, 1996 |
| src/kraft/proc\_identity.py                      |       44 |        6 |     86% |24-25, 33-34, 96-97 |
| src/kraft/progress.py                            |      195 |        1 |     99% |       389 |
| src/kraft/rate\_limit\_retry.py                  |       73 |        8 |     89% |56, 171-173, 194-197 |
| src/kraft/redact.py                              |       48 |        2 |     96% |     53-54 |
| src/kraft/registration.py                        |      119 |        0 |    100% |           |
| src/kraft/remote/\_\_init\_\_.py                 |        0 |        0 |    100% |           |
| src/kraft/remote/blobs.py                        |       56 |        0 |    100% |           |
| src/kraft/remote/bundle.py                       |       67 |        7 |     90% |58, 83, 94-95, 116, 131-132 |
| src/kraft/remote/channels.py                     |       65 |       13 |     80% |62-63, 68-71, 74-75, 93-97 |
| src/kraft/remote/check.py                        |       92 |        9 |     90% |96, 134-135, 145-146, 149-150, 154, 157 |
| src/kraft/remote/daemon.py                       |      151 |        6 |     96% |46-47, 82, 201-202, 204 |
| src/kraft/remote/files.py                        |      143 |        4 |     97% |56, 118, 169-170 |
| src/kraft/remote/forwarder.py                    |       41 |        2 |     95% |     61-62 |
| src/kraft/remote/hub.py                          |      345 |       12 |     97% |207-209, 212-213, 289, 324, 399, 421, 428, 568-569 |
| src/kraft/remote/jobs.py                         |      292 |       14 |     95% |180-181, 217-220, 302, 326-327, 379-380, 408-410 |
| src/kraft/remote/launch.py                       |      220 |       15 |     93% |100-101, 147-158, 175-176, 217-218, 246, 249-251, 306, 333, 467 |
| src/kraft/remote/lfs.py                          |      141 |        4 |     97% |119, 212-213, 251 |
| src/kraft/remote/listener.py                     |       76 |        0 |    100% |           |
| src/kraft/remote/local\_jobs.py                  |      145 |       17 |     88% |59, 73, 77, 120-121, 135-136, 141-142, 158-160, 186-189, 205 |
| src/kraft/remote/local\_link.py                  |      279 |        7 |     97% |89, 322-324, 350, 370, 418 |
| src/kraft/remote/local\_serve.py                 |      130 |        7 |     95% |42-43, 74-75, 97-98, 158 |
| src/kraft/remote/machine.py                      |      435 |       42 |     90% |52, 127-130, 144-153, 250, 281-283, 308, 475, 502-504, 507-508, 520-522, 565-566, 674, 680-685, 698-700, 707-712, 733 |
| src/kraft/remote/machine\_config.py              |       23 |        0 |    100% |           |
| src/kraft/remote/paths.py                        |       19 |        0 |    100% |           |
| src/kraft/remote/placement.py                    |       85 |        1 |     99% |       120 |
| src/kraft/remote/protocol.py                     |      120 |        4 |     97% |211, 270-271, 279 |
| src/kraft/remote/registry.py                     |      155 |        0 |    100% |           |
| src/kraft/remote/respawn.py                      |       16 |        1 |     94% |        20 |
| src/kraft/remote/runs.py                         |      393 |       16 |     96% |103-104, 288-289, 327, 376, 470-471, 512, 527-528, 564-565, 567, 592-593 |
| src/kraft/remote/sandboxed.py                    |      146 |       19 |     87% |94, 99, 115-116, 235, 252-254, 271, 284-289, 296, 338-343 |
| src/kraft/remote/sockets.py                      |       27 |        2 |     93% |    31, 33 |
| src/kraft/remote/standin.py                      |       72 |       55 |     24% |44-45, 57-125 |
| src/kraft/remote/transport.py                    |       57 |        4 |     93% |36-37, 45, 73 |
| src/kraft/remote/workdir.py                      |       86 |        0 |    100% |           |
| src/kraft/render.py                              |      324 |       26 |     92% |76-77, 133, 140, 424, 435, 463-464, 493, 506, 512-516, 567-574, 650, 662, 688 |
| src/kraft/review.py                              |      183 |        5 |     97% |99, 227, 231, 279, 332 |
| src/kraft/review\_reply.py                       |      100 |        7 |     93% |105-106, 138-139, 144, 168, 231 |
| src/kraft/reviewed\_head.py                      |      128 |        3 |     98% |271-272, 274 |
| src/kraft/skill.py                               |       88 |        8 |     91% |83-84, 113, 199, 204-205, 209-210 |
| src/kraft/slices.py                              |      122 |        0 |    100% |           |
| src/kraft/slices\_docs.py                        |       19 |        0 |    100% |           |
| src/kraft/start\_check.py                        |       39 |        6 |     85% |40-42, 49-50, 58 |
| src/kraft/start\_queue.py                        |      143 |        6 |     96% |106, 151, 294-297 |
| src/kraft/storage.py                             |      304 |       18 |     94% |110-111, 140-141, 176-177, 193-194, 214, 264-271, 416, 551-554 |
| src/kraft/store/\_\_init\_\_.py                  |       15 |        0 |    100% |           |
| src/kraft/store/\_common.py                      |       51 |        2 |     96% |  137, 155 |
| src/kraft/store/budget.py                        |       85 |        3 |     96% |   147-153 |
| src/kraft/store/chain.py                         |      305 |        6 |     98% |334, 338, 664, 760-762 |
| src/kraft/store/counters.py                      |       57 |        0 |    100% |           |
| src/kraft/store/forge\_pins.py                   |       10 |        0 |    100% |           |
| src/kraft/store/forks.py                         |       43 |        0 |    100% |           |
| src/kraft/store/gates.py                         |      197 |        0 |    100% |           |
| src/kraft/store/intake.py                        |       14 |        0 |    100% |           |
| src/kraft/store/passes.py                        |       62 |        0 |    100% |           |
| src/kraft/store/repos.py                         |       19 |        0 |    100% |           |
| src/kraft/store/review.py                        |      181 |        4 |     98% |212, 217, 224-225 |
| src/kraft/store/sessions.py                      |      216 |        0 |    100% |           |
| src/kraft/store/slices.py                        |      132 |        7 |     95% |126-127, 143-144, 242, 301, 319 |
| src/kraft/store/work\_items.py                   |      413 |        6 |     99% |153, 437, 483, 611, 807, 814 |
| src/kraft/subagents.py                           |      132 |        3 |     98% | 30, 34-35 |
| src/kraft/takeover.py                            |      265 |       12 |     95% |104, 230-233, 254, 303, 356, 410, 434, 439, 461 |
| src/kraft/takeover\_lookup.py                    |       72 |        5 |     93% |48, 64, 72, 75-76 |
| src/kraft/templates/\_\_init\_\_.py              |        0 |        0 |    100% |           |
| src/kraft/templates/catalogue.py                 |       86 |        0 |    100% |           |
| src/kraft/templates/environment.py               |      390 |        6 |     98% |610, 612, 678-679, 703-704 |
| src/kraft/templates/extension.py                 |      216 |        9 |     96% |68-69, 133, 210, 230, 236, 248, 291-292 |
| src/kraft/templates/forks.py                     |      108 |        0 |    100% |           |
| src/kraft/templates/library.py                   |      979 |       25 |     97% |161, 292-293, 341, 361, 550-551, 570, 592-593, 606-607, 657, 666-667, 805, 1275, 1303, 1379-1380, 1583, 1608-1610, 1680, 1805 |
| src/kraft/templates/models.py                    |     1224 |       14 |     99% |130, 133, 889-890, 971, 1077, 1285, 1608, 2049, 2341-2342, 2594, 2648, 2877 |
| src/kraft/templates/one\_off.py                  |       85 |        4 |     95% |79, 101, 122, 145 |
| src/kraft/templates/positions.py                 |       57 |        0 |    100% |           |
| src/kraft/templates/retry.py                     |      116 |       11 |     91% |149-150, 206-207, 211, 221-223, 226-227, 234 |
| src/kraft/templates/revision.py                  |      344 |       22 |     94% |252, 299, 305, 310-312, 366, 431-432, 441-443, 512-516, 566, 656, 669, 718-719, 721, 735 |
| src/kraft/templates/slicing.py                   |      143 |       12 |     92% |122, 136, 143, 148, 171-172, 183, 235, 238, 241, 268, 306 |
| src/kraft/triggers.py                            |       79 |        6 |     92% |107-108, 148-151 |
| src/kraft/update.py                              |      332 |       18 |     95% |125-129, 134, 219-220, 249-252, 371-372, 374, 475-476, 583, 603, 615 |
| src/kraft/usage.py                               |      575 |       26 |     95% |120-121, 227, 366, 487, 547, 567-568, 571-572, 616, 697, 721-722, 993-994, 1099-1100, 1133-1134, 1250-1251, 1286-1287, 1437, 1449 |
| src/kraft/vocab/\_\_init\_\_.py                  |        8 |        0 |    100% |           |
| src/kraft/vocab/display.py                       |       21 |        0 |    100% |           |
| src/kraft/vocab/events/\_\_init\_\_.py           |       33 |        0 |    100% |           |
| src/kraft/vocab/events/chain.py                  |       37 |        0 |    100% |           |
| src/kraft/vocab/events/escalation.py             |       15 |        0 |    100% |           |
| src/kraft/vocab/events/forge.py                  |       42 |        0 |    100% |           |
| src/kraft/vocab/events/gate.py                   |       27 |        0 |    100% |           |
| src/kraft/vocab/events/limit.py                  |       17 |        0 |    100% |           |
| src/kraft/vocab/events/remote.py                 |       13 |        0 |    100% |           |
| src/kraft/vocab/events/sandbox.py                |       14 |        0 |    100% |           |
| src/kraft/vocab/events/session.py                |       17 |        0 |    100% |           |
| src/kraft/vocab/events/settings.py               |       15 |        0 |    100% |           |
| src/kraft/vocab/events/traits.py                 |        8 |        0 |    100% |           |
| src/kraft/vocab/events/work\_item.py             |       44 |        0 |    100% |           |
| src/kraft/vocab/review.py                        |       22 |        0 |    100% |           |
| src/kraft/vocab/session.py                       |       43 |        0 |    100% |           |
| src/kraft/vocab/sql.py                           |       29 |        0 |    100% |           |
| src/kraft/vocab/stop.py                          |       28 |        0 |    100% |           |
| src/kraft/vocab/total.py                         |       11 |        0 |    100% |           |
| src/kraft/vocab/work\_item.py                    |      106 |        0 |    100% |           |
| src/kraft/waits.py                               |      164 |        8 |     95% |422, 497-499, 509-512 |
| src/kraft/when\_free.py                          |      431 |       30 |     93% |77, 156-158, 197-199, 248, 394, 396, 442-444, 586-588, 602, 617-623, 631-644, 652, 814 |
| src/kraft/worker/\_\_init\_\_.py                 |        0 |        0 |    100% |           |
| src/kraft/worker/backends/\_\_init\_\_.py        |       36 |        0 |    100% |           |
| src/kraft/worker/backends/bwrap.py               |      325 |       26 |     92% |172, 215, 260-263, 278-279, 295, 317, 330, 382, 385, 389, 406, 420, 446, 531-532, 536, 568, 600, 627, 630-632 |
| src/kraft/worker/backends/docker.py              |      763 |       54 |     93% |338-341, 353-360, 437, 552, 600, 609-610, 628, 658, 683-684, 711, 714-717, 819, 1035-1036, 1149-1150, 1177, 1237, 1329-1332, 1425-1426, 1451-1452, 1495, 1559-1560, 1604, 1633, 1703-1704, 1712-1713, 1753-1754, 1853-1854, 1878-1879 |
| src/kraft/worker/backends/docker\_forward.py     |      136 |        7 |     95% |92-93, 95, 214-216, 224 |
| src/kraft/worker/backends/seatbelt.py            |      150 |        3 |     98% |   367-369 |
| src/kraft/worker/ca.py                           |      108 |        1 |     99% |       306 |
| src/kraft/worker/callback.py                     |       37 |        1 |     97% |        43 |
| src/kraft/worker/channel.py                      |      174 |        7 |     96% |179, 187, 221-222, 323, 349-350 |
| src/kraft/worker/egress.py                       |      518 |       36 |     93% |292-293, 299, 340-342, 361, 398, 404, 420-421, 431, 449, 451, 511, 572, 580-581, 716, 734, 792, 808, 841-842, 844-845, 857, 860, 890-891, 941-946 |
| src/kraft/worker/env.py                          |       11 |        0 |    100% |           |
| src/kraft/worker/host\_view.py                   |      206 |       11 |     95% |164, 166-167, 173, 186, 212-213, 218, 222, 337, 349 |
| src/kraft/worker/inject.py                       |      238 |       18 |     92% |194, 214, 230, 241, 253, 351, 365, 374, 384, 390, 393, 407, 410, 415, 424-427 |
| src/kraft/worker/kit.py                          |      421 |       10 |     98% |124, 238-240, 430, 669-670, 672, 698, 732 |
| src/kraft/worker/mounts.py                       |      102 |        2 |     98% |   230-231 |
| src/kraft/worker/os\_init.py                     |      424 |      211 |     50% |77, 87, 91-102, 111-196, 203-218, 237, 245-263, 284, 286-292, 296-297, 310-311, 331-332, 363-364, 384, 390-392, 404, 432, 487-491, 515-516, 521-584, 588-592, 596 |
| src/kraft/worker/os\_seccomp.py                  |       34 |        0 |    100% |           |
| src/kraft/worker/reattach.py                     |      454 |       31 |     93% |125-126, 135-136, 219-220, 357, 412, 424-425, 457, 530, 559-560, 568, 584-585, 666, 866-867, 893-897, 928, 986-990, 1003-1004, 1048-1049 |
| src/kraft/worker/refstore.py                     |      325 |        9 |     97% |210, 213, 222, 426-427, 589-590, 620, 643 |
| src/kraft/worker/sandbox.py                      |      169 |        5 |     97% |134, 178-179, 216, 241 |
| src/kraft/worker/session\_mcp.py                 |       23 |        4 |     83% |45, 50-51, 53 |
| src/kraft/worker/shim.py                         |       10 |        0 |    100% |           |
| src/kraft/worker/steering.py                     |       37 |        0 |    100% |           |
| src/kraft/worker/tree\_walk.py                   |       99 |       12 |     88% |71-72, 132-133, 135-136, 171-172, 181-182, 185-186 |
| src/kraft/worker/worktree\_read.py               |       90 |        8 |     91% |52, 165-167, 170-174, 182-183 |
| src/kraft/ws.py                                  |       72 |        3 |     96% |     77-79 |
| src/kraft/yamlload.py                            |       11 |        0 |    100% |           |
| **TOTAL**                                        | **68953** | **3322** | **95%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/itsOmidKarami/kraft/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/itsOmidKarami/kraft/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/itsOmidKarami/kraft/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/itsOmidKarami/kraft/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2FitsOmidKarami%2Fkraft%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/itsOmidKarami/kraft/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.