"""Starting food categories, from sir's Food & Beverage Category Master (Dec 2026).

Used once to fill the admin-editable FoodCategory tables.
"""

FOOD_CATEGORY_SEED = {
    "restaurant": [
        ("Breakfast & Tiffins", ["Idli","Dosa","Vada","Poori","Upma","Pongal","Pesarattu","Uttapam"]),
        ("Meals & Thalis", ["Veg Meals","Non-Veg Meals","Special Meals","Mini Meals","Executive Meals","Thali"]),
        ("Biryani & Rice", ["Chicken Biryani","Mutton Biryani","Veg Biryani","Egg Biryani","Pulao","Fried Rice","Plain Rice","Special Rice"]),
        ("Curries & Gravies", ["Chicken Curry","Mutton Curry","Fish Curry","Egg Curry","Paneer Curry","Veg Curry","Dal"]),
        ("Starters", ["Chicken Starters","Mutton Starters","Fish Starters","Prawn Starters","Veg Starters","Paneer Starters","Egg Starters"]),
        ("Breads & Rotis", ["Chapati","Roti","Butter Naan","Plain Naan","Paratha","Kulcha","Rumali Roti"]),
        ("Chinese & Indo-Chinese", ["Noodles","Veg Fried Rice","Chicken Fried Rice","Manchurian","Momos","Schezwan Items"]),
        ("Fast Food", ["Burger","Pizza","Sandwich","French Fries","Rolls & Wraps","Pasta","Hot Dogs"]),
        ("Snacks", ["Samosa","Bajji","Punugulu","Pakoda","Puffs","Cutlet","Chat Items"]),
        ("Desserts & Sweets", ["Ice Cream","Cakes","Gulab Jamun","Rasmalai","Indian Sweets","Brownies","Pastries"]),
        ("Beverages", ["Tea","Coffee","Cool Drinks","Fresh Juices","Milkshakes","Lassi","Buttermilk","Water Bottles"]),
        ("Combos & Special Offers", ["Breakfast Combos","Lunch Combos","Dinner Combos","Biryani Combos","Family Packs","Budget Meals"]),
    ],
    "bakery": [
        ("Cakes", ["Birthday Cakes","Photo Cakes","Chocolate Cakes","Black Forest","Red Velvet","Cheesecakes","Custom Cakes"]),
        ("Pastries", ["Chocolate Pastry","Pineapple Pastry","Black Forest Pastry","Red Velvet Pastry"]),
        ("Breads", ["White Bread","Brown Bread","Milk Bread","Wheat Bread","Multigrain Bread"]),
        ("Buns & Rolls", ["Burger Buns","Pav Buns","Sweet Buns","Cream Rolls"]),
        ("Puffs & Savouries", ["Veg Puff","Egg Puff","Chicken Puff","Paneer Puff","Samosa","Cutlet"]),
        ("Cookies & Biscuits", ["Butter Cookies","Chocolate Cookies","Oat Cookies","Cream Biscuits"]),
        ("Snacks", ["Khari","Rusk","Toast","Donuts","Muffins"]),
        ("Sweets", ["Brownies","Cupcakes","Tarts","Indian Sweets"]),
        ("Chocolates", ["Chocolates","Truffles","Chocolate Boxes"]),
        ("Beverages", ["Tea","Coffee","Cold Coffee","Cool Drinks"]),
    ],
    "cafe": [
        ("Hot Coffee", ["Espresso","Cappuccino","Latte","Americano","Mocha","Filter Coffee"]),
        ("Cold Coffee", ["Iced Coffee","Cold Brew","Frappe","Iced Latte"]),
        ("Tea", ["Regular Tea","Green Tea","Lemon Tea","Masala Tea"]),
        ("Cool Drinks", ["Mojito","Iced Tea","Lemonade","Mocktails"]),
        ("Sandwiches", ["Veg Sandwich","Cheese Sandwich","Chicken Sandwich","Club Sandwich"]),
        ("Burgers", ["Veg Burger","Chicken Burger","Cheese Burger"]),
        ("Pizza", ["Veg Pizza","Chicken Pizza","Cheese Pizza"]),
        ("Pasta", ["White Sauce Pasta","Red Sauce Pasta","Pink Sauce Pasta"]),
        ("Desserts", ["Brownies","Waffles","Pancakes","Cheesecakes","Ice Cream"]),
        ("Snacks", ["French Fries","Nachos","Garlic Bread","Nuggets"]),
        ("Combos", ["Coffee Combos","Breakfast Combos","Snack Combos"]),
    ],
    "juice_shop": [
        ("Fresh Fruit Juices", ["Orange","Mosambi","Watermelon","Pomegranate","Pineapple","Apple","Grape"]),
        ("Mixed Fruit Juices", ["Mixed Fruit","Seasonal Fruit","Special Mix"]),
        ("Milkshakes", ["Mango","Banana","Chocolate","Strawberry","Vanilla","Oreo"]),
        ("Smoothies", ["Banana Smoothie","Berry Smoothie","Mango Smoothie","Protein Smoothie"]),
        ("Sugarcane & Coconut", ["Sugarcane Juice","Tender Coconut Water"]),
        ("Lassi & Buttermilk", ["Sweet Lassi","Salt Lassi","Mango Lassi","Buttermilk"]),
        ("Falooda", ["Royal Falooda","Kulfi Falooda","Dry Fruit Falooda"]),
        ("Ice Cream & Desserts", ["Ice Cream","Sundaes","Fruit Salad"]),
        ("Healthy Drinks", ["Carrot Juice","Beetroot Juice","ABC Juice","Detox Drinks"]),
        ("Special Drinks", ["Badam Milk","Rose Milk","Dry Fruit Milk"]),
    ],
}
